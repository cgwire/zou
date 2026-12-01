#!/usr/bin/env python
import base64
import os
import sys
import tempfile
import zlib

import orjson as json

from zou.remote.config_payload import (
    check_config_version,
    get_config_from_payload,
    get_file_from_storage,
    get_storage,
    is_missing_object_error,
    make_key,
    put_file_to_storage,
    setup_logging,
)
from zou.utils.movie import (
    EncodingParameters,
    build_playlist_movie,
    concat_demuxer,
    concat_filter,
)

logger = setup_logging()


# Storage prefixes a movie may sit under, best first: the normalization
# settings decide which versions exist (SKIP_NORMALIZATION_HIGHDEF keeps
# lowdef only, SKIP_NORMALIZATION_FULL with PREVIEW_SAVE_SOURCE_FILE keeps
# the source only).
MOVIE_PREFIXES = ["previews", "lowdef", "source"]


def _fetch_input(storage, outdir, input_id):
    """
    Fetch one movie from the object storage, whichever version it holds.
    Return a (local path, file name) tuple. Try the next version only if
    the storage confirmed that this one does not exist: a transient error
    stops the fetch, so that the playlist is not built from a lower
    version. If no version exists, raise the error of the last one.
    """
    last_error = None
    for prefix in MOVIE_PREFIXES:
        filename = f"cache-{prefix}-{input_id}.mp4"
        file_path = os.path.join(outdir, filename)
        try:
            return (
                get_file_from_storage(
                    storage, file_path, make_key(prefix, input_id)
                ),
                filename,
            )
        except Exception as error:
            # A failed read leaves an empty or partial file behind, which
            # the next attempt must not take for a fetched movie.
            if os.path.exists(file_path):
                os.remove(file_path)
            if not is_missing_object_error(error):
                raise
            logger.warning(
                "Movie %s not read from %s (%s), trying the next version",
                input_id,
                prefix,
                error,
            )
            last_error = error
    raise last_error


def _fetch_inputs(storage, outdir, preview_file_ids):
    """
    Fetch inputs from object storage, return a list of
    (local path, file name) tuples.
    """
    return [
        _fetch_input(storage, outdir, input_id)
        for input_id in preview_file_ids
    ]


def _run_build_playlist(input_paths, output_movie_path, enc_params, full):
    """
    Build the playlist movie. Unless full is True, try first the concat
    demuxer, which copies the streams. If it fails, build again with the
    concat filter, which re-encodes. Return the result dict of
    build_playlist_movie.
    """
    is_build_successful = False
    if not full:
        try:
            result = build_playlist_movie(
                concat_demuxer,
                input_paths,
                output_movie_path,
                **enc_params._asdict(),
            )
            if result["success"] and os.path.exists(output_movie_path):
                is_build_successful = True
            elif result.get("message"):
                logger.warning(
                    "concat_demuxer rejected the previews (%s), falling "
                    "back to the re-encoding concat_filter",
                    result["message"],
                )
        except Exception:
            logger.warning(
                "concat_demuxer failed, falling back to concat_filter",
                exc_info=True,
            )

    if not is_build_successful:
        result = build_playlist_movie(
            concat_filter,
            input_paths,
            output_movie_path,
            **enc_params._asdict(),
        )
    return result


def main():
    """
    Generate a playlist movie from the preview files listed in the payload,
    upload generated file in the object storage. Exit with code 1 if the
    build fails.
    We assume that this script is launched in the context of a Nomad job.
    Arguments are retrieved from a payload file at JSON format.
    Nevertheless this script can be run directly from the command line.
    """
    config = get_config_from_payload()
    check_config_version(config)
    storage = get_storage(config, "movies")

    with tempfile.TemporaryDirectory() as tmpdir:
        enc_params = EncodingParameters(
            width=config["width"], height=config["height"], fps=config["fps"]
        )

        input_zipped = base64.b64decode(config["input"])
        preview_file_ids = json.loads(zlib.decompress(input_zipped))
        input_paths = _fetch_inputs(storage, tmpdir, preview_file_ids)

        output_movie_path = os.path.join(tmpdir, config["output_filename"])
        result = _run_build_playlist(
            input_paths,
            output_movie_path,
            enc_params,
            config["full"] == "true",
        )

        if result["success"]:
            put_file_to_storage(
                storage, output_movie_path, config["output_key"]
            )
        else:
            logger.error(
                f"Playlist creation failed: {result.get('message')}",
            )
            sys.exit(1)


if __name__ == "__main__":
    main()
