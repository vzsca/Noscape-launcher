ARG BASE_IMAGE
FROM ${BASE_IMAGE}

USER 10001:10001
CMD ["python", "-u", "-c", "import time; print('NOSCAPE_E2E_READY', flush=True); time.sleep(3600)"]
