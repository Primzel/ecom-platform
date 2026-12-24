# clamd sidecar for the themes_uploads Celery worker (production). Build it from a digest-pinned upstream image and
# push it to the environment's private registry; the task definition refers to the result by digest (ClamdImageUri).
#
#   docker build -f clamav/Dockerfile --build-arg CLAMAV_IMAGE=clamav/clamav@sha256:<digest> -t <ecr-repo>:clamd-<date> clamav/
#
# There is deliberately no default: an unpinned tag must never reach production. See docs/themes.md,
# "Deploying store themes", for the provenance check and how to find the digest.
ARG CLAMAV_IMAGE
FROM ${CLAMAV_IMAGE}

COPY clamd.conf /etc/clamav/clamd.conf
# In the task, only the worker container (same network namespace) talks to clamd: listen on loopback only.
RUN sed -i 's/^TCPAddr .*/TCPAddr 127.0.0.1/' /etc/clamav/clamd.conf \
    && grep -qx 'TCPAddr 127.0.0.1' /etc/clamav/clamd.conf \
    && grep -qx 'User clamav' /etc/clamav/clamd.conf

HEALTHCHECK --interval=30s --timeout=10s --start-period=300s --retries=3 CMD clamdscan --ping 3 || exit 1
