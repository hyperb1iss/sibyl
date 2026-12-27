"""Where jobs wait in Redis.

A worker of 1.8.0 or earlier stores an entry as its job carries it, over
whatever was stored since. During an upgrade such workers run beside newer
servers, and after a rollback they find what a newer server left. So the jobs of
this version wait in a queue that those workers don't read.

What a 1.8.0 server asks for stays in the queue where it put it, and workers of
this version read that one too (sibyl.jobs.earlier_version).
"""

from arq.constants import default_queue_name

JOBS_QUEUE = "sibyl:jobs:queue"
OLD_QUEUE = default_queue_name
