import contextlib
import logging
import math
import os
import shutil
import subprocess
import tempfile
import uuid
from collections import namedtuple
from fractions import Fraction

import ffmpeg

logger = logging.getLogger(__name__)
loghandler = logging.StreamHandler()
loghandler.setLevel(logging.INFO)
formatter = logging.Formatter(
    "%(asctime)s,%(msecs)d %(levelname)-8s [%(filename)s:%(lineno)d] %(message)s",
    datefmt="%Y-%m-%d:%H:%M:%S",
)
loghandler.setFormatter(formatter)
logger.addHandler(loghandler)

# Encoding defaults, in Mbit/s for the bitrates. The web app overrides them
# from its config; the remote worker reads them from its payload.
DEFAULT_HIGHDEF_BITRATE = 28
DEFAULT_LOWDEF_BITRATE = 6
DEFAULT_ENCODING_PRESET = "medium"
DEFAULT_VBV_BUFSIZE_FACTOR = 2

EncodingParameters = namedtuple(
    "EncodingParameters", ["width", "height", "fps"]
)


def log_ffmpeg_error(e, action):
    """
    Log the stdout and stderr of a failed ffmpeg run. Both are empty when
    the run did not capture them.
    """
    logger.info(f"Error (in action {action}):")
    if e.stdout:
        logger.info(f"stdout:\n{e.stdout.decode(errors='replace')}\n======")
    if e.stderr:
        logger.error(f"stderr:\n{e.stderr.decode(errors='replace')}\n======")


def save_file(tmp_folder, instance_id, file_to_save):
    """
    Save given flask file in tmp_folder as `<instance_id><extension>.tmp`
    and return its path. This function should only be used for temporary
    storage.
    """
    # Keep the real extension with its dot: the later steps rebuild their
    # temporary names from it.
    extension = os.path.splitext(file_to_save.filename or "")[1].lower()
    file_name = f"{instance_id}{extension}.tmp"
    file_path = os.path.join(tmp_folder, file_name)
    file_to_save.save(file_path)
    return file_path


def generate_thumbnail(movie_path):
    """
    Generate a thumbnail to represent the movie given at movie path. It
    takes a picture at the first frame of the movie.
    """
    file_source_name = os.path.basename(movie_path)
    # Unique suffix: two concurrent processings of the same movie must
    # not write to the same temp path.
    file_target_name = f"{file_source_name[:-4]}_{uuid.uuid4().hex}.png"
    file_target_path = os.path.join(tempfile.gettempdir(), file_target_name)

    try:
        # `update=1` lets the image2 muxer write a single PNG to a
        # plain (non-pattern) filename on ffmpeg ≥ 6, which otherwise
        # refuses the path and skips the write.
        ffmpeg.input(movie_path, ss="00:00:00").output(
            file_target_path, vframes=1, update=1
        ).overwrite_output().run(quiet=True)
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, "an error occured during generate_thumbnail")
        raise (e)
    except Exception:
        logger.error("Error while generating thumbnail", exc_info=1)
        raise
    return file_target_path


def extract_frame_from_movie(movie_path, frame_number, movie_fps):
    """
    Extract a frame from the movie given at movie path. It takes a picture
    at frame_number (1 is the first frame), timed with movie_fps, and
    returns the path of the PNG in the temporary folder.
    """
    import opentimelineio as otio

    file_source_name = os.path.basename(movie_path)
    file_target_name = (
        f"{file_source_name[:-4]}_{frame_number}_{uuid.uuid4().hex}.png"
    )
    file_target_path = os.path.join(tempfile.gettempdir(), file_target_name)

    frame_time = otio.opentime.RationalTime(
        frame_number - 1, float(movie_fps)
    ).to_time_string()

    try:
        # ffmpeg ≥ 6 rejects non-pattern filenames in the image2 muxer
        # unless `-update 1` is set. Without it the muxer logs "filename
        # does not contain an image sequence pattern" and the frame is
        # not always written. `update=1` keeps the single-PNG path
        # explicit and works on older ffmpeg too.
        ffmpeg.input(movie_path, ss=frame_time).output(
            file_target_path, vframes=1, update=1
        ).overwrite_output().run(quiet=False)
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, "extracting_frame")
        raise (e)

    return file_target_path


def generate_tile(movie_path):
    """
    Generates a tile from a movie.
    """
    file_source_name = os.path.basename(movie_path)
    file_target_name = f"{file_source_name[:-4]}_tile_{uuid.uuid4().hex}.png"
    file_target_path = os.path.join(tempfile.gettempdir(), file_target_name)
    video_track = get_video_track(movie_path, "generate_tile")
    duration = get_movie_duration(video_track=video_track)
    fps = get_movie_fps(video_track=video_track)
    # round, not int: a probed duration a hair under the frame count
    # (64.9999 for 65 frames) would drop the last frame (#1248).
    duration_in_frames = round(duration * fps)
    rows = min(math.ceil(duration_in_frames / 8), 480)
    ratio = get_movie_display_aspect_ratio(video_track=video_track)
    height = 100
    width = math.ceil(height * ratio)
    if rows == 480:
        select = (
            rf"select='not(mod(n\,{math.ceil(duration_in_frames / 3840)}))',"
        )
    else:
        select = ""
    try:
        # One decoding thread: the tile is built next to the API. The
        # duration can be underestimated, so the filter emits a second,
        # partial sheet: keep the first one, the muxer refuses to write
        # two frames to a plain filename.
        ffmpeg.input(movie_path, threads=1).output(
            file_target_path,
            vf=f"{select}scale={width}:{height},tile=8x{rows}",
            vframes=1,
            update=1,
            threads=1,
        ).overwrite_output().run(quiet=True)
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, "An error occured while generating the tile.")
        raise e

    return file_target_path


def get_video_track(movie_path, action_name="get_video_track"):
    """
    Returns the video track of a movie.
    """
    try:
        probe = ffmpeg.probe(movie_path, select_streams="v")
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, action_name)
        raise (e)
    video_track = next(
        (
            stream
            for stream in probe["streams"]
            if stream["codec_type"] == "video"
        ),
        None,
    )
    return video_track


def get_movie_size(movie_path=None, video_track=None):
    """
    Returns movie resolution as a (width, height) tuple, read from the
    video track. Returns (1, 1) when the movie has no video track.
    """
    if video_track is None:
        video_track = get_video_track(movie_path, "get_movie_size")
    width = 1
    height = 1
    if video_track is not None:
        width = int(video_track["width"])
        height = int(video_track["height"])
    return (width, height)


def get_movie_fps(movie_path=None, video_track=None):
    """
    Returns movie fps as a float. Returns 25 when the movie has no video
    track or when its frame rate is unknown.
    """
    if video_track is None:
        video_track = get_video_track(movie_path, "get_movie_fps")
    fps = 25
    if video_track is not None:
        # ffprobe reports "0/0" for streams without reliable timing
        # (attached cover art for instance): keep the default then.
        try:
            fps = float(Fraction(video_track["r_frame_rate"]))
        except (ValueError, ZeroDivisionError):
            pass
    return fps


def get_movie_display_aspect_ratio(movie_path=None, video_track=None):
    """
    Returns movie display aspect ratio, if display aspect ratio
    is not set, fallback on width / height.
    """
    if video_track is None:
        video_track = get_video_track(
            movie_path, "get_movie_display_aspect_ratio"
        )
    ratio = 1
    if video_track is not None:
        try:
            width, height = video_track["display_aspect_ratio"].split(":")
        except KeyError:
            width, height = video_track["width"], video_track["height"]
        ratio = float(width) / float(height)
    return ratio


def get_movie_duration(movie_path=None, video_track=None):
    """
    Returns movie duration in seconds, read from the video track. Returns 0
    when the movie has no video track. Raises KeyError when the track has
    no duration (WebM and Matroska streams often have none).
    """
    if video_track is None:
        video_track = get_video_track(movie_path, "get_movie_duration")
    duration = 0
    if video_track is not None:
        duration = float(video_track["duration"])
    return duration


def normalize_encoding(
    movie_path,
    task,
    file_target_path,
    fps,
    bitrate,
    width,
    height,
    keyframes=1,
    preset=DEFAULT_ENCODING_PRESET,
    vbv_bufsize_factor=DEFAULT_VBV_BUFSIZE_FACTOR,
):
    """
    Encode a movie with libx264 at given bitrate in Mbit/s. The bitrate
    also caps the rate over the VBV buffer, so a player receiving that
    rate never starves; a zero factor drops the cap.
    """
    # ffmpeg's color_primaries/trc/colorspace output flags only tag the
    # metadata; they shift perceived colors on untagged sources.
    logger.info(task)
    rate_control = {"b": f"{bitrate}M"}
    if vbv_bufsize_factor > 0:
        rate_control["maxrate"] = f"{bitrate}M"
        rate_control["bufsize"] = f"{bitrate * vbv_bufsize_factor}M"
    # Pad the audio with silence to the end of the video. Sources often
    # carry a shorter soundtrack (and the silent one add_empty_soundtrack
    # builds ends early too): Firefox then stalls on the last frames.
    audio_filters = {}
    try:
        video_duration = get_movie_duration(movie_path)
    except (KeyError, ValueError):
        video_duration = 0
    if video_duration > 0:
        audio_filters["af"] = f"apad=whole_dur={video_duration}"
    stream = ffmpeg.input(movie_path)
    stream = ffmpeg.output(
        stream.video,
        stream.audio,
        file_target_path,
        pix_fmt="yuv420p",
        format="mp4",
        r=fps,
        preset=preset,
        vcodec="libx264",
        movflags="+faststart",
        x264opts=f"keyint={keyframes}:scenecut=0",
        vf=(
            # De-anamorph first so anamorphic sources (non-square pixels)
            # are fit by their *display* size, not their raster size; a
            # no-op for the common square-pixel case (sar == 1). Then fit
            # inside the target canvas preserving the ratio and pad with
            # black bars instead of stretching.
            "scale=trunc(iw*sar/2)*2:ih,"
            f"scale={width}:{height}:"
            "force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,"
            "setsar=1"
        ),
        **rate_control,
        **audio_filters,
    )
    try:
        logger.info(f"ffmpeg {' '.join(stream.get_args())}")
        stream.run(quiet=False, capture_stderr=True, overwrite_output=True)
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, task)
        raise (e)


def normalize_movie(
    movie_path,
    fps,
    width,
    height,
    skip_high_def=False,
    highdef_bitrate=DEFAULT_HIGHDEF_BITRATE,
    lowdef_bitrate=DEFAULT_LOWDEF_BITRATE,
    preset=DEFAULT_ENCODING_PRESET,
    vbv_bufsize_factor=DEFAULT_VBV_BUFSIZE_FACTOR,
):
    """
    Normalize movie using fps, width and height given in parameter. When
    width is None, it is computed from height and the source ratio.
    Generates a high def movie and a low def movie, at given bitrates in
    Mbit/s. When skip_high_def is True, only the low def movie is generated
    and the returned high def path is None. A movie without a soundtrack
    gets a silent one first, written in place over movie_path.
    Returns (high def path, low def path, error). When the silent
    soundtrack cannot be added, no movie is encoded and error is set.
    """
    file_source_name = os.path.basename(movie_path)
    unique_suffix = uuid.uuid4().hex
    file_target_name = f"{file_source_name[:-8]}_{unique_suffix}.mp4"
    file_target_path = (
        None
        if skip_high_def
        else os.path.join(tempfile.gettempdir(), file_target_name)
    )
    low_file_target_name = f"{file_source_name[:-8]}_{unique_suffix}_low.mp4"
    low_file_target_path = os.path.join(
        tempfile.gettempdir(), low_file_target_name
    )

    w, h = get_movie_size(movie_path)
    resize_factor = w / h

    if width is None:
        width = math.floor(resize_factor * height)

    if width % 2 == 1:
        width = width + 1

    if height % 2 == 1:
        height = height + 1

    err = None
    if not has_soundtrack(movie_path):
        error_code, _, err = add_empty_soundtrack(movie_path)
        if error_code != 0:
            return file_target_path, low_file_target_path, err
        else:
            err = None

    # High def version
    if skip_high_def:
        logger.info("Skip high def version")
    else:
        normalize_encoding(
            movie_path,
            "Compute high def version",
            file_target_path,
            fps,
            highdef_bitrate,
            width,
            height,
            keyframes=2,
            preset=preset,
            vbv_bufsize_factor=vbv_bufsize_factor,
        )

    # Low def version
    low_width = 1280
    low_height = math.floor((height / width) * low_width)
    if low_height % 2 == 1:
        low_height = low_height + 1
    normalize_encoding(
        movie_path,
        "Compute low def version",
        low_file_target_path,
        fps,
        lowdef_bitrate,
        low_width,
        low_height,
        keyframes=2,
        preset=preset,
        vbv_bufsize_factor=vbv_bufsize_factor,
    )

    return file_target_path, low_file_target_path, err


def get_empty_soundtrack_path(file_path):
    """
    Path of the temporary output add_empty_soundtrack writes for given movie,
    with the same container extension so ffmpeg picks the right muxer. A
    trailing .tmp (the upload marker) is looked through, not taken as the
    extension.
    """
    base_path = file_path[:-4] if file_path.endswith(".tmp") else file_path
    extension = os.path.splitext(base_path)[1].lstrip(".").lower() or "mp4"
    if extension == "webm":
        # WebM only takes Vorbis or Opus audio: the aac track goes into an
        # mp4 container instead, which the retry below re-encodes the
        # video for when the muxer refuses it as is.
        extension = "mp4"
    return f"{file_path}_empty_audio.{extension}"


def add_empty_soundtrack(file_path, try_count=1):
    """
    Add a silent aac soundtrack to the movie at file_path, in place. If
    ffmpeg fails, re-encode the video with libx264 (in place too) and try
    again once. Returns (ffmpeg return code, stdout, stderr text). The
    stderr text is None when the return code is 0.
    """
    tmp_file_path = get_empty_soundtrack_path(file_path)

    with contextlib.suppress(FileNotFoundError):
        os.remove(tmp_file_path)

    args = [
        "ffmpeg",
        "-hide_banner",
        "-f",
        "lavfi",
        "-i",
        "anullsrc",
        "-i",
        file_path,
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-map",
        "0:a",
        "-map",
        "1:v",
        "-shortest",
        tmp_file_path,
    ]
    logger.info(f"Launch ffmpeg with args: {' '.join(args)}")
    sp = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, error = sp.communicate()

    err = None
    if sp.returncode != 0 and error:
        err = "\n".join(str(error).split("\\n"))

    logger.info(f"add_empty_soundtrack.sp.returncode: {sp.returncode}")
    if sp.returncode == 0:
        # The video is copied as is, so the movie needs no trim. A stream
        # copy cut with -ss would drop the first keyframe of a movie with
        # B-frames, and every frame up to the next one.
        shutil.copyfile(tmp_file_path, file_path)
    else:
        logger.error(f"Err in soundtrack: {err}")
        logger.error(f"Err code: {sp.returncode}")
        if try_count <= 1:
            width, height = get_movie_size(file_path)
            # libx264 refuses an odd dimension with yuv420p.
            if width % 2 == 1:
                width = width + 1
            if height % 2 == 1:
                height = height + 1
            stream = ffmpeg.input(file_path)
            stream = ffmpeg.output(
                stream.video,
                tmp_file_path,
                pix_fmt="yuv420p",
                format="mp4",
                preset="slow",
                vcodec="libx264",
                movflags="+faststart",
                s=f"{width}x{height}",
            )
            try:
                logger.info(f"ffmpeg {' '.join(stream.get_args())}")
                stream.run(
                    quiet=False, capture_stderr=True, overwrite_output=True
                )
            except ffmpeg._run.Error as e:
                log_ffmpeg_error(
                    e,
                    "Try to convert video after first add_empty_soundtrack fail",
                )
                with contextlib.suppress(FileNotFoundError):
                    os.remove(tmp_file_path)
                raise (e)
            shutil.copyfile(tmp_file_path, file_path)
            return add_empty_soundtrack(file_path, try_count=2)

    # A failed run can leave a partial output behind.
    with contextlib.suppress(FileNotFoundError):
        os.remove(tmp_file_path)
    return sp.returncode, out, err


def has_soundtrack(file_path):
    """
    Returns True if the movie has at least one audio stream.
    """
    try:
        audio = ffmpeg.probe(file_path, select_streams="a")
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, "has_soundtrack")
        raise (e)
    return len(audio["streams"]) > 0


def build_playlist_movie(
    concat, tmp_file_paths, movie_file_path, width, height, fps
):
    """
    Build a single movie file from a playlist. Each movie without a
    soundtrack gets a silent one first, in place. Then concat joins the
    movies. fps is not used: the movies keep their own frame rate.
    Returns a dict with a success flag and a message.
    """
    in_files = []
    result = {"message": "", "success": False}
    if len(tmp_file_paths) > 0:
        first_movie_file_path, _ = tmp_file_paths[0]
        if width is None:
            width, height = get_movie_size(first_movie_file_path)

        # The concatenation maps an audio stream from every movie.
        for tmp_file_path, file_name in tmp_file_paths:
            if not has_soundtrack(tmp_file_path):
                ret, _, err = add_empty_soundtrack(tmp_file_path)
                if err:
                    result["message"] += f"{err}\n"
                if ret != 0:
                    return result
            in_files.append(tmp_file_path)

        concat_result = concat(in_files, movie_file_path, width, height)
        if concat_result.get("message"):
            result["message"] += concat_result.get("message")
        result["success"] = concat_result.get("success", True)

    return result


def concat_demuxer(in_files, output_path, width, height):
    """
    Concatenate media files with exactly the same codec and codec
    parameters. Different container formats can be used and it can be used
    with any container formats. The streams are copied, so width and
    height are not used. Returns the run_ffmpeg dict, or a failure dict
    when the stream layouts of the files do not match.
    """

    first_layout = None
    video_durations = {}
    for input_path in in_files:
        try:
            info = ffmpeg.probe(input_path)
        except ffmpeg._run.Error as e:
            log_ffmpeg_error(e, "concat_demuxer")
            raise (e)
        # The concat demuxer matches streams across files by index, so
        # every file must share the stream layout of the first one.
        codec_types = [stream["codec_type"] for stream in info["streams"]]
        if first_layout is None:
            first_layout = codec_types
        elif codec_types != first_layout:
            return {
                "success": False,
                "message": (
                    f"{input_path} has a stream layout ({codec_types}) "
                    f"different from the first file's ({first_layout})"
                ),
            }
        # NLE exports often carry a timecode (tmcd) or other data stream
        # next to video and audio. The output only maps video and audio,
        # so ignore anything else instead of rejecting the file.
        streams = [
            stream
            for stream in info["streams"]
            if stream["codec_type"] in ("video", "audio")
        ]
        if len(streams) != 2:
            return {
                "success": False,
                "message": (
                    f"{input_path} has an unexpected video/audio stream "
                    f"number ({len(streams)})"
                ),
            }

        stream_infos = {streams[0]["codec_type"], streams[1]["codec_type"]}
        if stream_infos != {"video", "audio"}:
            return {
                "success": False,
                "message": (
                    f"{input_path} has unexpected stream type ({stream_infos})"
                ),
            }
        video_durations[input_path] = next(
            stream.get("duration")
            for stream in streams
            if stream["codec_type"] == "video"
        )

    with tempfile.NamedTemporaryFile(mode="w") as temp:
        for input_path in in_files:
            temp.write(f"file '{input_path}'\n")
            # The demuxer offsets the next file by the container duration,
            # which follows the audio: AAC overshoots the last video frame
            # by a few ms, and the CFR output fills the accumulated gap with
            # a duplicated frame. Offset by the video duration instead.
            if video_durations[input_path]:
                temp.write(f"duration {video_durations[input_path]}\n")
        temp.flush()

        stream = ffmpeg.input(temp.name, format="concat", safe=0)
        stream = ffmpeg.output(
            stream.video,
            stream.audio,
            output_path,
            # setpts: AAC priming shifts the first video frame off zero,
            # which the CFR output pads with a duplicated frame.
            vf="select=concatdec_select,setpts=N/FR/TB",
            af="aselect=concatdec_select,aresample=async=1",
        )
        return run_ffmpeg(stream, "-xerror")


def concat_filter(in_files, output_path, width, height):
    """
    Concatenate media files with different codecs or different codec
    properties. Each video is scaled to width x height without keeping its
    ratio. Returns the run_ffmpeg dict.
    """
    streams = []
    for input_path in in_files:
        in_file = ffmpeg.input(input_path)
        streams.append(
            in_file["v"].filter("setsar", "1/1").filter("scale", width, height)
        )
        streams.append(in_file["a"])

    joined = ffmpeg.concat(*streams, v=1, a=1).node
    video = joined[0]
    audio = joined[1]
    stream = ffmpeg.output(audio, video, output_path)
    return run_ffmpeg(stream)


def run_ffmpeg(stream, *args):
    """
    Run ffmpeg and handles the result by creating a dict containing a success
    flag and a error message if success is set to False.
    """
    result = {}
    try:
        stream.overwrite_output().run(cmd=("ffmpeg",) + args)
        result["success"] = True
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, "run_ffmpeg/ffmpeg._run.Error")
        result["success"] = False
        result["message"] = str(e)
    except Exception as e:
        logger.error(e)
        result["success"] = False
        result["message"] = str(e)
    return result
