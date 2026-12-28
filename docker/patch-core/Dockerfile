# patch-core. The build context is the folder that contains core/, see
# docker/compose.yml.
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# "1" also installs Moonshine and Kokoro. Needed only when PATCH_STT
# or PATCH_TTS names one of them.
ARG ALL_ENGINES=0

COPY core/requirements.txt core/requirements-engines.txt core/
RUN pip install --no-cache-dir -r core/requirements.txt \
 && if [ "$ALL_ENGINES" = "1" ]; then \
      pip install --no-cache-dir -r core/requirements-engines.txt; fi

COPY core core

EXPOSE 8765
CMD ["python", "-m", "core"]
