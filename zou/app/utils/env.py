import os

from zou.app.utils.string import strtobool


def envtobool(key, default=False):
    """
    Convert an environment variable to a boolean value.
    If the environment variable cannot be converted, raise ValueError.
    """
    try:
        return strtobool(os.getenv(key, default))
    except ValueError:
        raise ValueError(
            f"Environment variable {key} cannot be converted to a boolean value."
        )


def env_to_list(key, default=None, separator=";"):
    """
    Convert an environment variable to a list. The separator splits the
    items. Spaces around an item and empty items are removed.
    """
    env_value = os.getenv(key, None)
    if env_value is None:
        return default if default is not None else []
    return [
        item.strip() for item in env_value.split(separator) if item.strip()
    ]
