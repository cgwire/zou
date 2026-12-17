import contextlib
import json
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

# Encoding defaults. The bitrates are in Mbit/s. The web app overrides them
# with its config. The remote worker reads them from its payload.
DEFAULT_HIGHDEF_BITRATE = 28
DEFAULT_LOWDEF_BITRATE = 6
DEFAULT_ENCODING_PRESET = "medium"
DEFAULT_VBV_BUFSIZE_FACTOR = 2

# In seconds. A blocked ffmpeg would else hold its worker forever. The limit of
# an encoding is the limit of a job, also when there is no job queue.
ENCODING_TIMEOUT = int(os.getenv("JOB_QUEUE_TIMEOUT", 3600))
PROBE_TIMEOUT = 120

# The containers of the movies that the API accepts. ffmpeg finds the container
# from the content, not from the extension. Without this list, a text file
# named .mov can be a playlist that makes ffmpeg read other files of the host.
MOVIE_FORMATS = (
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,ogg,mpeg,mpegts,"
    "mpegvideo,m4v,flv,mxf"
)

EncodingParameters = namedtuple(
    "EncodingParameters", ["width", "height", "fps"]
)


def log_ffmpeg_error(e, action):
    """
    Log the stdout and stderr of a failed ffmpeg run. If the run did not
    capture them, both are empty.
    """
    logger.info(f"Error (in action {action}):")
    if e.stdout:
        logger.info(f"stdout:\n{e.stdout.decode(errors='replace')}\n======")
    if e.stderr:
        logger.error(f"stderr:\n{e.stderr.decode(errors='replace')}\n======")


def wait_for_process(process, name="ffmpeg", timeout=ENCODING_TIMEOUT):
    """
    Wait for the end of the given process and return its stdout and stderr. If
    the wait stops (timeout, job stopped), kill the process. On a timeout,
    raise ffmpeg.Error.
    """
    try:
        return process.communicate(timeout=timeout)
    except BaseException as e:
        process.kill()
        process.wait()
        if isinstance(e, subprocess.TimeoutExpired):
            message = f"{name} stopped after {timeout} seconds."
            raise ffmpeg.Error(name, None, message.encode()) from e
        raise


def run_stream(stream, timeout=ENCODING_TIMEOUT, **kwargs):
    """
    Run the given ffmpeg stream, as stream.run does, but with a timeout. The
    run overwrites its output.
    """
    process = stream.run_async(overwrite_output=True, **kwargs)
    out, error = wait_for_process(process, timeout=timeout)
    if process.returncode != 0:
        raise ffmpeg.Error("ffmpeg", out, error)


def open_movie(movie_path, **kwargs):
    """
    Return the ffmpeg input of a movie, as ffmpeg.input does, but refuse all
    the formats that are not movie containers.
    """
    return ffmpeg.input(movie_path, format_whitelist=MOVIE_FORMATS, **kwargs)


def probe(movie_path, select_streams=None):
    """
    Return the ffprobe description of a movie, as ffmpeg.probe does, but with
    a timeout and for the movie containers only.
    """
    args = ["ffprobe", "-show_format", "-show_streams", "-of", "json"]
    args += ["-format_whitelist", MOVIE_FORMATS]
    if select_streams is not None:
        args += ["-select_streams", select_streams]
    process = subprocess.Popen(
        args + [movie_path], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    out, error = wait_for_process(process, "ffprobe", PROBE_TIMEOUT)
    if process.returncode != 0:
        raise ffmpeg.Error("ffprobe", out, error)
    return json.loads(out.decode("utf-8"))


def save_file(tmp_folder, instance_id, file_to_save):
    """
    Save the given flask file in tmp_folder as
    `<instance_id>_<unique suffix><extension>.tmp` and return its path. Use
    this function only for temporary storage.
    """
    # Keep the real extension with its dot: the later steps rebuild their
    # temporary names from it.
    extension = os.path.splitext(file_to_save.filename or "")[1].lower()
    # Two uploads for the same instance must not write to the same file.
    file_name = f"{instance_id}_{uuid.uuid4().hex}{extension}.tmp"
    file_path = os.path.join(tmp_folder, file_name)
    # ZouRequest wrote a large upload in this folder: link it, a copy of some
    # gigabytes blocks the worker and takes the disk space two times.
    upload_path = getattr(file_to_save.stream, "name", None)
    if isinstance(upload_path, str) and os.path.dirname(
        upload_path
    ) == os.path.abspath(tmp_folder):
        file_to_save.stream.flush()
        try:
            os.link(upload_path, file_path)
            return file_path
        except OSError:
            # The file system has no hard links.
            pass
    file_to_save.save(file_path)
    return file_path


def generate_thumbnail(movie_path):
    """
    Generate a thumbnail for the movie at movie_path. It takes a picture
    of the first frame of the movie.
    """
    file_source_name = os.path.basename(movie_path)
    # Use a unique suffix. Two parallel runs on the same movie must not
    # write to the same temporary path.
    file_target_name = f"{file_source_name[:-4]}_{uuid.uuid4().hex}.png"
    file_target_path = os.path.join(tempfile.gettempdir(), file_target_name)

    try:
        run_stream(
            open_movie(movie_path, ss="00:00:00").output(
                file_target_path, vframes=1, update=1
            ),
            timeout=PROBE_TIMEOUT,
            quiet=True,
        )
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, "an error occurred during generate_thumbnail")
        raise
    except Exception:
        logger.error("Error while generating thumbnail", exc_info=True)
        raise
    return file_target_path


def extract_frame_from_movie(movie_path, frame_number, movie_fps):
    """
    Extract a frame from the movie at movie_path. It takes a picture at
    frame_number (1 is the first frame) and uses movie_fps to compute the
    time. It returns the path of the PNG in the temporary folder. If the
    frame is past the end of the movie, it raises ValueError.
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
        # If `-update 1` is not set, ffmpeg 6 and later reject a filename
        # without a pattern in the image2 muxer. The muxer then logs
        # "filename does not contain an image sequence pattern" and does
        # not always write the frame. `update=1` makes the single PNG path
        # explicit. It also works on older ffmpeg versions.
        run_stream(
            open_movie(movie_path, ss=frame_time).output(
                file_target_path, vframes=1, update=1
            ),
            timeout=PROBE_TIMEOUT,
        )
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, "extracting_frame")
        raise

    # Past the end of the movie, ffmpeg exits with 0 and writes nothing.
    if not os.path.exists(file_target_path):
        raise ValueError(f"Frame {frame_number} is past the end of the movie.")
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
    # Use round, not int. If the probed duration is a little less than the
    # frame count (64.9999 for 65 frames), int drops the last frame (#1248).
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
        # Use one decoding thread: the tile build runs next to the API. If
        # the probed duration is too low, the filter makes a second,
        # partial sheet. Keep only the first sheet: the muxer refuses to
        # write two frames to a plain filename.
        run_stream(
            open_movie(movie_path, threads=1).output(
                file_target_path,
                vf=f"{select}scale={width}:{height},tile=8x{rows}",
                vframes=1,
                update=1,
                threads=1,
            ),
            quiet=True,
        )
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, "An error occurred while generating the tile.")
        raise e

    return file_target_path


def get_video_track(movie_path, action_name="get_video_track"):
    """
    Returns the video track of a movie.
    """
    try:
        description = probe(movie_path, select_streams="v")
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, action_name)
        raise
    video_track = next(
        (
            stream
            for stream in description["streams"]
            if stream["codec_type"] == "video"
        ),
        None,
    )
    return video_track


def get_movie_size(movie_path=None, video_track=None):
    """
    Returns the movie resolution as a (width, height) tuple, read from the
    video track. If the movie has no video track, returns (1, 1).
    """
    if video_track is None:
        video_track = get_video_track(movie_path, "get_movie_size")
    width = 1
    height = 1
    if video_track is not None:
        width = int(video_track["width"])
        height = int(video_track["height"])
    return width, height


def get_movie_fps(movie_path=None, video_track=None):
    """
    Returns the movie fps as a float. If the movie has no video track or
    its frame rate is unknown, returns 25.
    """
    if video_track is None:
        video_track = get_video_track(movie_path, "get_movie_fps")
    fps = 25
    if video_track is not None:
        # For a stream without reliable timing (for example, attached cover
        # art), ffprobe gives "0/0". Keep the default then.
        try:
            fps = float(Fraction(video_track["r_frame_rate"]))
        except (ValueError, ZeroDivisionError):
            pass
    return fps


def get_movie_display_aspect_ratio(movie_path=None, video_track=None):
    """
    Returns the display aspect ratio of the movie. If the display aspect
    ratio is not set, uses width / height.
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
    Returns the movie duration in seconds, read from the video track. If
    the movie has no video track, returns 0. If the track has no duration,
    raises KeyError (WebM and Matroska streams often have none).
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
    keyframes=2,
    preset=DEFAULT_ENCODING_PRESET,
    vbv_bufsize_factor=DEFAULT_VBV_BUFSIZE_FACTOR,
):
    """
    Encode a movie with libx264 at the given bitrate in Mbit/s. The
    bitrate is also the maximum rate over the VBV buffer, so that a player
    that receives that rate never runs out of data. If vbv_bufsize_factor
    is 0, there is no maximum rate.
    """
    # The color_primaries, trc and colorspace output flags of ffmpeg only
    # tag the metadata. On untagged sources, they change the visible colors.
    logger.info(task)
    rate_control = {"b": f"{bitrate}M"}
    if vbv_bufsize_factor > 0:
        rate_control["maxrate"] = f"{bitrate}M"
        rate_control["bufsize"] = f"{bitrate * vbv_bufsize_factor}M"
    # Add silence to the audio until the end of the video. Sources often
    # have a shorter soundtrack, and the silent soundtrack of
    # add_empty_soundtrack also ends early. Then Firefox stops on the last
    # frames.
    audio_filters = {}
    try:
        video_duration = get_movie_duration(movie_path)
    except (KeyError, ValueError):
        video_duration = 0
    if video_duration > 0:
        audio_filters["af"] = f"apad=whole_dur={video_duration}"
    stream = open_movie(movie_path)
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
            # First, de-anamorph the source, so that the next scale fits
            # anamorphic sources (non-square pixels) by their *display*
            # size, not their raster size. For square pixels (sar == 1),
            # this step does nothing. Then fit the movie in the target
            # canvas with the same ratio, and add black bars. Do not
            # stretch the movie.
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
        run_stream(stream, pipe_stderr=True)
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, task)
        raise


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
    Normalize the movie with the given fps, width and height. If width is
    None, compute it from height and the source ratio.
    Generate a high def movie and a low def movie, at the given bitrates in
    Mbit/s. If skip_high_def is True, generate only the low def movie and
    return None as the high def path. If the movie has no soundtrack,
    first add a silent one, written in place over movie_path.
    Return (high def path, low def path, error). If the silent soundtrack
    cannot be added, encode no movie and set error.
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

    try:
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
    except BaseException:
        # The caller does not know these paths: remove the partial movies.
        for path in (file_target_path, low_file_target_path):
            if path is not None:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(path)
        raise

    return file_target_path, low_file_target_path, err


def get_empty_soundtrack_path(file_path):
    """
    Return the path of the temporary output that add_empty_soundtrack
    writes for the given movie. The path keeps the container extension, so
    that ffmpeg selects the correct muxer. A trailing .tmp (the upload
    marker) is not the extension: the function uses the extension before
    it.
    """
    base_path = file_path[:-4] if file_path.endswith(".tmp") else file_path
    extension = os.path.splitext(base_path)[1].lstrip(".").lower() or "mp4"
    if extension == "webm":
        # WebM accepts only Vorbis or Opus audio, so put the aac track in
        # an mp4 container. If the muxer refuses the video as is, the retry
        # below re-encodes it.
        extension = "mp4"
    return f"{file_path}_empty_audio.{extension}"


def add_empty_soundtrack(file_path, try_count=1):
    """
    Add a silent aac soundtrack to the movie at file_path, in place. If
    ffmpeg fails, re-encode the video with libx264 (in place too) and try
    again one time. Returns (ffmpeg return code, stdout, stderr text). If
    the return code is 0, the stderr text is None.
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
        "-format_whitelist",
        MOVIE_FORMATS,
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
    out, error = wait_for_process(sp)

    err = None
    if sp.returncode != 0 and error:
        err = "\n".join(str(error).split("\\n"))

    logger.info(f"add_empty_soundtrack.sp.returncode: {sp.returncode}")
    if sp.returncode == 0:
        # ffmpeg copies the video as is, so the movie needs no trim. On a
        # movie with B-frames, a stream copy cut with -ss drops the first
        # keyframe and all the frames until the next keyframe.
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
            stream = open_movie(file_path)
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
                run_stream(stream, pipe_stderr=True)
            except ffmpeg._run.Error as e:
                log_ffmpeg_error(
                    e,
                    "Try to convert video after first add_empty_soundtrack fail",
                )
                with contextlib.suppress(FileNotFoundError):
                    os.remove(tmp_file_path)
                raise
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
        audio = probe(file_path, select_streams="a")
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, "has_soundtrack")
        raise
    return len(audio["streams"]) > 0


def build_playlist_movie(tmp_file_paths, movie_file_path, width, height):
    """
    Build a single movie file from a playlist. If a movie has no
    soundtrack, first add a silent one in place. Then concatenate the
    movies. The output has the frame rate of the first movie. Returns a dict with a success flag and a message.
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

        concat_result = concat_demuxer(
            in_files, movie_file_path, width, height
        )
        if concat_result.get("message"):
            result["message"] += concat_result.get("message")
        result["success"] = concat_result.get("success", True)

    return result


def concat_demuxer(in_files, output_path, width, height):
    """
    Concatenate media files that have the same video codec into one movie,
    encoded again with libx264. Scales each video to width x height, and
    does not keep its ratio. ffmpeg reads the files one by one, so the
    memory use does not depend on their number. Can write temporary files
    next to the inputs. Returns the run_ffmpeg dict.
    """
    reference = None
    entries = []
    for input_path in in_files:
        streams = _probe_streams(input_path)
        # The concat demuxer matches the streams by index, and reads the
        # timestamps of every file with the time bases of the first one. A
        # file that differs loses its audio sync, without an error.
        if reference is None:
            reference = {
                stream["codec_type"]: stream["time_base"]
                for stream in reversed(streams)
            }
        codec_types = [stream["codec_type"] for stream in streams]
        if codec_types[:2] != ["video", "audio"] or any(
            stream["time_base"] != reference[stream["codec_type"]]
            for stream in streams[:2]
        ):
            result, input_path = _align_streams(input_path, reference)
            if not result["success"]:
                return result
            streams = _probe_streams(input_path)
        entries.append((input_path, streams[0].get("duration")))

    with tempfile.NamedTemporaryFile(mode="w") as temp:
        for input_path, video_duration in entries:
            temp.write(f"file '{input_path}'\n")
            # The demuxer moves the next file by the container duration,
            # which follows the audio. AAC goes a few ms past the last video
            # frame, and the CFR output fills the total gap with a duplicate
            # frame. Use the video duration as the offset.
            if video_duration:
                temp.write(f"duration {video_duration}\n")
        temp.flush()

        # reinit_filter: without it, a change of resolution restarts setpts
        # at zero and the output loses frames without an error.
        stream = ffmpeg.input(
            temp.name, format="concat", safe=0, **{"reinit_filter:v": 0}
        )
        stream = ffmpeg.output(
            stream["v:0"],
            stream["a:0"],
            output_path,
            # setpts: the AAC priming moves the first video frame away from
            # zero. The CFR output fills this gap with a duplicate frame.
            vf=(
                "select=concatdec_select,setpts=PTS-STARTPTS,"
                f"scale={width}:{height},setsar=1"
            ),
            af="aselect=concatdec_select,aresample=async=1",
        )
        return run_ffmpeg(stream, "-xerror")


def _probe_streams(input_path):
    """
    Return the ffprobe streams of a movie.
    """
    try:
        return probe(input_path)["streams"]
    except ffmpeg._run.Error as e:
        log_ffmpeg_error(e, "concat_demuxer")
        raise


def _align_streams(input_path, time_bases):
    """
    Copy a movie next to itself with the video first, the audio second, and
    the given time bases by codec type. Only the audio is encoded again.
    Returns a (run_ffmpeg dict, copy path) tuple.
    """
    aligned_path = f"{input_path}.aligned.mp4"
    source = open_movie(input_path)
    stream = ffmpeg.output(
        source["v:0"],
        source["a:0"],
        aligned_path,
        vcodec="copy",
        acodec="aac",
        # In a mp4, the audio time base is the sample rate.
        ar=Fraction(time_bases["audio"]).denominator,
        video_track_timescale=Fraction(time_bases["video"]).denominator,
    )
    return run_ffmpeg(stream), aligned_path


def run_ffmpeg(stream, *args):
    """
    Run ffmpeg and return a dict with a success flag. If success is False,
    the dict also has an error message.
    """
    result = {}
    try:
        run_stream(stream, cmd=("ffmpeg",) + args)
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
