# Image of the nightly backup CronJob (infra/helm/benger/templates/cronjob-backup.yaml).
#
# One image for every step of the job: pg_dump (database), mc (copy of the
# object store and the offsite upload) and age (encryption). Before this
# image the job ran `apk add --no-cache age` from the Alpine mirror at 02:00
# every night, so a mirror outage or a tampered package decided whether a
# backup was written.
#
# pg_dump must be at least the major version of the running server, or the
# dump comes out with no tables (2026-04-28: a postgres:15 client against a
# PG 18 server). Keep the major here in step with the server's binary and do
# not take a major bump without moving the server first.
#
# Built and pushed by .github/workflows/build-backup-image.yml to the tag
# named by backup.image in infra/helm/benger/values.yaml; deployments pin the
# pushed digest.

FROM docker.io/pgsty/mc:RELEASE.2026-09-16T00-00-00Z@sha256:cfc83108c3abb371f8fb84d99c1fdc88f8c237e022409b0081fb7c0a3be634dd AS mc

FROM docker.io/library/postgres:18-alpine@sha256:8b91ad9fee480dd9c050dd82285299bd6922db2a7cf19afb00fdb936ec561ce5

# Fails the build, not a night's backup, when a tool is missing or broken.
RUN apk add --no-cache age \
    && age --version \
    && age-keygen --version
COPY --from=mc /usr/bin/mc /usr/local/bin/mc
RUN mc --version >/dev/null && pg_dump --version

LABEL org.opencontainers.image.source="https://github.com/SebastianNagl/benger-platform" \
      org.opencontainers.image.description="BenGER backup job: pg_dump 18, age and mc"
