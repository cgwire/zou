#!/usr/bin/env python
import os
import sys
import tempfile

from zou.app.utils.thumbnail import (
    generate_preview_variants,
    turn_into_thumbnail,
)
from zou.remote.config_payload import (
    check_config_version,
    get_config_from_payload,
    get_file_from_storage,
    get_storage,
    make_key,
    put_file_to_storage,
    setup_logging,
)
from zou.utils.movie import (
    generate_thumbnail,
    generate_tile,
    normalize_movie,
)

logger = setup_logging()


def main():
    """
    Normalize given preview file in two videos (high def and low def) and
    upload them to the movies storage. With a payload of version 2, also
    build the thumbnails and the tile and upload them to the pictures
    storage. The payload can narrow the encoding down: skip_high_def
    drops the high def version, skip_normalization drops both and leaves
    only the thumbnails and the tile to build.
    Exit with code 1 if the normalization fails.
    We assume that this script is launched in the context of a Nomad
    job. Arguments are retrieved from a payload file at JSON format.
    Nevertheless this script can be run directly from the command line.
    """
    config = get_config_from_payload()
    version = check_config_version(config)
    storage = get_storage(config, "movies")

    with tempfile.TemporaryDirectory() as tmpdir:
        # The encoders write the movies, thumbnails and tile to the system
        # temporary folder: point it to this job folder, removed at exit.
        tempfile.tempdir = tmpdir
        preview_file_id = config["preview_file_id"]
        file_path = _fetch_movie_file(storage, tmpdir, preview_file_id)
        if config.get("skip_normalization", False):
            # Nothing to encode: the job still runs to build the thumbnails
            # and the tile, and Zou serves the source movie as is.
            logger.info("Skip normalization, no movie encoded")
            high_def_path, low_def_path, err = None, None, None
        else:
            high_def_path, low_def_path, err = _run_normalize_movie(
                config, file_path
            )

        if err is None:
            if high_def_path is not None:
                put_file_to_storage(
                    storage,
                    high_def_path,
                    make_key("previews", preview_file_id),
                )
            if low_def_path is not None:
                put_file_to_storage(
                    storage,
                    low_def_path,
                    make_key("lowdef", preview_file_id),
                )
            # Thumbnails and tile are built from the movie that was actually
            # produced: the low def one when the high def is skipped, the
            # downloaded source when nothing was encoded at all.
            movie_path = high_def_path or low_def_path or file_path
            logger.info(f"Normalization succeeded {movie_path}")

            if version >= 2:
                pictures_storage = get_storage(config, "pictures")
                _generate_and_upload_thumbnails(
                    pictures_storage,
                    movie_path,
                    preview_file_id,
                )
                _generate_and_upload_tile(
                    pictures_storage,
                    movie_path,
                    preview_file_id,
                )
        else:
            logger.error(f"Normalization failed: {err}")
            sys.exit(1)


def _fetch_movie_file(storage, outdir, preview_file_id):
    """
    Download the source movie file to outdir, unless a non-empty copy is
    already there. Return its local path.
    """
    prefix = "source"
    filename = f"cache-previews-{preview_file_id}.mp4"
    file_path = os.path.join(outdir, filename)
    return get_file_from_storage(
        storage, file_path, make_key(prefix, preview_file_id)
    )


def _run_normalize_movie(config, movie_path):
    # Encoding settings are optional in the payload: a web app that
    # predates them gets the defaults of the encoder.
    options = {
        key: config[key]
        for key in (
            "highdef_bitrate",
            "lowdef_bitrate",
            "preset",
            "vbv_bufsize_factor",
        )
        if key in config
    }
    return normalize_movie(
        movie_path,
        config["fps"],
        config["width"],
        config["height"],
        skip_high_def=config.get("skip_high_def", False),
        **options,
    )


def _generate_and_upload_thumbnails(
    pictures_storage, movie_path, preview_file_id
):
    """
    Generate thumbnail from movie, resize it, create variants
    (thumbnails, thumbnails-square, previews) and upload all to the
    pictures storage.
    """
    from zou.utils.movie import get_movie_size

    size = get_movie_size(movie_path)
    original_picture_path = generate_thumbnail(movie_path)
    turn_into_thumbnail(original_picture_path, size)

    variants = generate_preview_variants(
        original_picture_path, preview_file_id
    )
    variants.append(("original", original_picture_path))

    for prefix, path in variants:
        put_file_to_storage(
            pictures_storage, path, make_key(prefix, preview_file_id)
        )
        os.remove(path)
    logger.info(f"Thumbnails uploaded for {preview_file_id}")


def _generate_and_upload_tile(pictures_storage, movie_path, preview_file_id):
    """
    Generate tile mosaic from movie and upload to pictures storage. A
    failure is logged, not raised: the job still succeeds without a tile.
    """
    try:
        tile_path = generate_tile(movie_path)
        put_file_to_storage(
            pictures_storage,
            tile_path,
            make_key("tiles", preview_file_id),
        )
        os.remove(tile_path)
        logger.info(f"Tile uploaded for {preview_file_id}")
    except Exception:
        logger.error("Failed to create tile", exc_info=True)


if __name__ == "__main__":
    main()
