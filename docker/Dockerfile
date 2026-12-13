# mediawash image: Debian trixie-slim (by digest) + python3.13 from Debian's signed APT (pinned versions) +
# Pillow 13.0.0 installed from ONE wheel checked by sha256, without pip. Built only in a disposable VM
# (scripts/vm_inside.sh), never on a developer machine. The same image runs the api and the worker.
ARG BASE
FROM ${BASE}
ARG PY3_VERSION
ARG PY313_VERSION
ARG PILLOW_WHEEL
ARG PILLOW_SHA256
RUN test -n "$PY3_VERSION" && test -n "$PY313_VERSION" \
 && apt-get update \
 && apt-get install -y --no-install-recommends "python3=${PY3_VERSION}" "python3.13=${PY313_VERSION}" \
 && rm -rf /var/lib/apt/lists/*
COPY vendor/${PILLOW_WHEEL} /tmp/wheel/${PILLOW_WHEEL}
COPY scripts/install_wheel.py /tmp/wheel/install_wheel.py
RUN python3 -I /tmp/wheel/install_wheel.py "/tmp/wheel/${PILLOW_WHEEL}" "${PILLOW_SHA256}" \
      /usr/local/lib/python3.13/dist-packages "PIL,pillow.libs,pillow-13.0.0.dist-info" \
 && rm -rf /tmp/wheel
COPY src/mediawash/ /usr/local/lib/python3.13/dist-packages/mediawash/
RUN chown -R root:root /usr/local/lib/python3.13/dist-packages/mediawash \
 && find /usr/local/lib/python3.13/dist-packages/mediawash -type d -exec chmod 755 {} + \
 && find /usr/local/lib/python3.13/dist-packages/mediawash -type f -exec chmod 644 {} + \
 && python3 -I -B -c "import PIL, mediawash, importlib.util as u; from PIL import features as f; \
assert PIL.__version__ == '13.0.0', PIL.__version__; \
assert u.find_spec('pillow_heif') is None, 'pillow-heif must not be in the 0.1.0 image'; \
assert f.check('avif'), 'avif'; \
assert f.check('jpg') and f.check('webp') and f.check('zlib'), 'codecs'; \
print('versions', PIL.__version__, f.version('jpg'), f.version('webp'), f.version('zlib'))" \
 && install -d -o 65534 -g 65534 -m 700 /jobs
USER 65534:65534
WORKDIR /jobs
