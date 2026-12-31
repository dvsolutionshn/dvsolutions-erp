"""Upgrade only the previously reviewed four APP locations, 201M to 501M."""
import time

try:
    from . import mobile_surgery_uploads_nginx as previous
except ImportError:
    import mobile_surgery_uploads_nginx as previous

OverlayError = previous.OverlayError
MAX_FILES_BYTES = 500 * 1024 * 1024
BODY_LIMIT = "501M"
BEGIN = previous.BEGIN.replace("200M", "500M")
END = previous.END.replace("200M", "500M")


def patch_nginx(source):
    if BEGIN in source or END in source:
        if source.count(BEGIN) != 1 or source.count(END) != 1:
            raise OverlayError("El bloque de subidas 500M está parcial o repetido.")
        old = source.replace(BEGIN, previous.BEGIN).replace(END, previous.END)
        start, end = old.index(previous.BEGIN), old.index(previous.END)
        block = old[start:end]
        if block.count("client_max_body_size 501M;") != 1:
            raise OverlayError("El límite móvil de 500M tiene cambios no revisados.")
        old = old[:start] + block.replace("client_max_body_size 501M;", "client_max_body_size 201M;") + old[end:]
        if previous.patch_nginx(old) != old:
            raise OverlayError("El proxy móvil no coincide con la versión previa revisada.")
        return source
    old = previous.patch_nginx(source)
    # Upgrade requires the existing 201M deployment, not an unreviewed proxy.
    if old != source:
        raise OverlayError("Falta el bloque móvil 201M esperado; no se amplió el proxy.")
    start, end = old.index(previous.BEGIN), old.index(previous.END)
    block = old[start:end]
    if block.count("client_max_body_size 201M;") != 1:
        raise OverlayError("El límite móvil anterior no coincide con el revisado.")
    result = old[:start] + block.replace("client_max_body_size 201M;", "client_max_body_size 501M;") + old[end:]
    return result.replace(previous.BEGIN, BEGIN).replace(previous.END, END)


def verify_live_limits():
    retry_deadline = time.monotonic() + 5
    while True:
        try:
            checks = []
            for slug in previous.SLUGS:
                checks.append(previous.header_probe(f"/{slug}/dashboard/citas/app/", MAX_FILES_BYTES + 65536, 100))
                checks.append(previous.header_probe(f"/{slug}/dashboard/citas/app/", 501 * 1024 * 1024 + 1, 413))
                checks.append(previous.header_probe(f"/{slug}/dashboard/citas/", 26 * 1024 * 1024, 413))
            checks.append(previous.header_probe("/outside_upload_scope/dashboard/citas/app/", 26 * 1024 * 1024, 413))
            return checks
        except OverlayError:
            if time.monotonic() >= retry_deadline:
                raise
            time.sleep(0.25)
