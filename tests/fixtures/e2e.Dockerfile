ARG BASE_IMAGE
FROM ${BASE_IMAGE}

USER 10001:10001
CMD ["python", "-u", "-c", "from pathlib import Path; import time; p=Path('/data/noscape-e2e.txt'); p.write_text(p.read_text() + 'boot\\n' if p.exists() else 'persistent-data'); print('NOSCAPE_E2E_READY', flush=True); time.sleep(3600)"]
