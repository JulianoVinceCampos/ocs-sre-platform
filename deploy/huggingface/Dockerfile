# Hugging Face Space (Docker SDK) that runs the published image. Copy this file and the
# README.md next to it into an empty Space; see docs/deploy/free-hosting.md. Docker Spaces needed a
# paid (PRO) Hugging Face plan as of December 2026; the free public demo runs on Render.
# Runs the image published by release.yml; the GHCR package must be public. A fork changes the
# account below (lowercase in the image name, as GHCR requires).
FROM ghcr.io/julianovincecampos/ocs-sre-platform:latest

# Spaces run the container as UID 1000; say so here (the image's own user is 10001). That
# user cannot write to /app/var, so state goes to /tmp (the demo would fall back to it anyway).
USER 1000:1000
ENV OCS_DEMO_DATA=/tmp/ocs-demo \
    OCS_DEMO_REPO_URL=https://github.com/JulianoVinceCampos/ocs-sre-platform

CMD ["ocs-demo"]
