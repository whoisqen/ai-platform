# Вигадані документи двох відділів; busybox дає змогу копіювати їх з init-контейнера.
FROM busybox:1.38.0-musl@sha256:d08c8fa1bd2ff48a2e28bab531d5076edf66eed42730a526557206210ebe529c
COPY --chmod=u=rwX,go=rX documents/ /demo-data/
COPY --chmod=u=rwX,go=rX questions/ /demo-questions/
USER 65534:65534
CMD ["find", "/demo-data", "-type", "f"]
