# Hugging Face Space (Docker SDK) that runs the published image. Copy this file and the
# README.md next to it into an empty Space; see docs/deploy/free-hosting.md.
# Replace OWNER with the GitHub account that publishes the image (it must be public).
FROM ghcr.io/owner/ocs-sre-platform:latest

# Spaces run the container as UID 1000, which cannot write to /app/var (UID 10001):
# the demo falls back to /tmp by itself, this only makes the choice explicit.
ENV OCS_DEMO_DATA=/tmp/ocs-demo \
    OCS_DEMO_REPO_URL=https://github.com/OWNER/ocs-sre-platform

CMD ["ocs-demo"]
