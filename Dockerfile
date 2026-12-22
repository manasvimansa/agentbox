# The image every agent runs in. It is only a toolbox: Python plus the basic
# Linux commands (ls, cat, grep, ...) that come with the Debian "slim" base.
#
# The safety flags (no network, read-only, non-root user, limits) are NOT here.
# They are given each time a container starts. The user id is also chosen then,
# so files in the workspace belong to whoever runs ./agentbox.
FROM python:3.12-slim-bookworm

# Do not leave __pycache__ folders in the agent's workspace.
ENV PYTHONDONTWRITEBYTECODE=1

# The program that carries out tool calls. It lives outside the workspace and is
# read-only for the agent. chmod makes it readable for any user id.
COPY container_helper.py /opt/agentbox/container_helper.py
RUN chmod -R a+rX /opt/agentbox

# The run's own workspace folder gets mounted here.
WORKDIR /workspace
