import logging

import redis
from rq import Queue, Worker

from zou.app import config
from zou.app.stores import redis_client

logger = logging.getLogger(__name__)

queue_store = None
job_queue = None

if config.ENABLE_JOB_QUEUE:
    queue_store = redis_client.get_client(config.KV_JOB_DB_INDEX)
    try:
        queue_store.ping()
    except redis.ConnectionError:
        if config.DEBUG:
            # Use this fallback for development only: fakeredis never runs
            # the jobs. In production, a job queue without Redis loses all
            # the jobs silently, so the startup fails instead.
            import fakeredis

            logger.warning(
                "Job queue Redis is unreachable, falling back to fakeredis: "
                "enqueued jobs will NOT run."
            )
            queue_store = fakeredis.FakeStrictRedis()
        else:
            raise
    job_queue = Queue(connection=queue_store)


def dispatch(func, *args, no_job=False, **job_options):
    """
    Run the function on the job queue if one is enabled, else run it now, in
    the calling thread. The job options are the ones of RQ: they have no
    effect without a queue. If no_job is set, do not use the queue. Return
    True if a job was queued.
    """
    if not config.ENABLE_JOB_QUEUE or no_job:
        func(*args)
        return False
    job_queue.enqueue(func, args=args, **job_options)
    return True


def count_workers():
    """
    Return the number of rq workers that listen to the job queue database.
    """
    # Do not run `rq info --url redis://:<password>@...` in a subprocess.
    # The Redis password goes in its argv, and all local users can read
    # it in ps. The status probe needs no authentication, so an attacker
    # chooses when it runs.
    connection = redis_client.get_client(
        config.KV_JOB_DB_INDEX, decode_responses=False
    )
    return Worker.count(connection=connection)


def count_started_jobs():
    """
    Return the number of jobs that run now in the job queue. Enable the
    job queue (ENABLE_JOB_QUEUE) before you call this function.
    """
    return job_queue.started_job_registry.count
