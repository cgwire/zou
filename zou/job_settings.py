from zou.app import config, create_app, db

REDIS_HOST = config.KEY_VALUE_STORE["host"]
REDIS_PORT = config.KEY_VALUE_STORE["port"]
REDIS_DB = config.KV_JOB_DB_INDEX
REDIS_PASSWORD = config.KEY_VALUE_STORE["password"]

# RQ runs each job in a fork of this process. Thus, build the application
# once here, so that a job does not do a full boot. This build also syncs
# the config to Redis. Then discard the database connections that a plugin
# can have opened: the forks must not share them.
app = create_app()
with app.app_context():
    db.engine.dispose()
