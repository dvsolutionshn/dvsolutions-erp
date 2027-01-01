"""201M envelope only for the four Evolution APP aliases; old bytes retained."""
import re
import time

try:
    from . import mobile_annex_200mb_nginx as previous
    from . import mobile_surgery_uploads_nginx as original
except ImportError:
    import mobile_annex_200mb_nginx as previous
    import mobile_surgery_uploads_nginx as original


OverlayError = original.OverlayError
SLUGS = original.SLUGS
MAX_FILES_BYTES = 200 * 1024 * 1024
BODY_LIMIT = "201M"
BEGIN = "    # BEGIN DV_APP_ANNEX_EVOLUTION_200M\n"
END = "    # END DV_APP_ANNEX_EVOLUTION_200M\n\n"
LOCATION = ("location ~ ^/(" + "|".join(SLUGS)
    + ")/dashboard/clinica/pacientes/[0-9]+/evolucion/registrar/app/$")


def _patch_unmarked(source):
    if (source.count(previous.BEGIN) != 1 or source.count(previous.END) != 1
            or previous.patch_nginx(source) != source):
        raise OverlayError("Faltan los bloques revisados de documentos 200M y cirugía 500M.")
    blocks = original._blocks(source)
    servers = []
    for node in blocks:
        if node["parent"] is None and node["header"] == "server":
            direct = original._direct_text(source, node, blocks)
            names = re.findall(r"(?m)^\s*server_name\s+([^;]+);", direct)
            if (len(names) == 1 and "dvsolutionshn.com" in names[0].split()
                    and re.search(r"(?m)^\s*listen\s+443\s+ssl\b", direct)):
                servers.append(node)
    if len(servers) != 1:
        raise OverlayError("No hay un único servidor HTTPS clínico revisado.")
    server = servers[0]
    children = [node for node in blocks if node["parent"] is server]
    defaults = [node for node in children if node["header"] == "location /"]
    if len(defaults) != 1:
        raise OverlayError("El proxy original no es único.")
    default = defaults[0]
    if any(node["parent"] is default for node in blocks):
        raise OverlayError("El proxy original contiene bloques adicionales.")
    body = source[default["open"] + 1:default["end"] - 1]
    if (len(re.findall(r"(?m)^\s*proxy_pass\s+http://127\.0\.0\.1:8001\s*;", body)) != 1
            or re.search(r"\b(client_max_body_size|include|return|rewrite|alias|root)\s", body)
            or re.findall(r"(?m)^\s*proxy_request_buffering\s+([^;]+);", body) not in ([], ["on"])):
        raise OverlayError("El proxy original tiene reglas no revisadas.")
    if re.findall(r"(?m)^\s*client_max_body_size\s+([^;]+);",
                  original._direct_text(source, server, blocks)) != ["25M"]:
        raise OverlayError("El límite original de PC no es 25M.")
    buffering = "" if re.search(r"(?m)^\s*proxy_request_buffering\s+on\s*;", body) else "\n        proxy_request_buffering on;"
    addition = (BEGIN + "    " + LOCATION + " {\n        client_max_body_size " + BODY_LIMIT
                + ";" + buffering + body + "}\n" + END)
    insertion = source.index(previous.BEGIN)
    return source[:insertion] + addition + source[insertion:]


def patch_nginx(source):
    if not isinstance(source, str) or "\x00" in source:
        raise OverlayError("La configuración Nginx no es texto válido.")
    if BEGIN not in source and END not in source:
        return _patch_unmarked(source)
    if source.count(BEGIN) != 1 or source.count(END) != 1:
        raise OverlayError("El bloque móvil de evolución está parcial o repetido.")
    start, end = source.index(BEGIN), source.index(END) + len(END)
    if end <= start:
        raise OverlayError("Los marcadores de evolución no están ordenados.")
    baseline = source[:start] + source[end:]
    if _patch_unmarked(baseline) != source:
        raise OverlayError("El bloque móvil de evolución contiene cambios no revisados.")
    return source


def _path(slug, *, app=True):
    return f"/{slug}/dashboard/clinica/pacientes/1/evolucion/registrar/" + ("app/" if app else "") + "?app=1"


def _fixed_probe_paths():
    return {_path(slug, app=app) for slug in SLUGS for app in (False, True)} | {
        "/outside_upload_scope/dashboard/clinica/pacientes/1/evolucion/registrar/app/?app=1"}


def header_probe(path, length, expected):
    """Fixed synthetic route, no authentication and zero file/form bytes."""
    if (path not in _fixed_probe_paths() or not isinstance(length, int) or isinstance(length, bool)
            or length <= 0 or expected not in {100, 413}):
        raise OverlayError("Sonda de evolución fuera de las rutas sintéticas autorizadas.")
    context = original.ssl.create_default_context()
    with original.socket.create_connection(("127.0.0.1", 443), timeout=5) as connection:
        with context.wrap_socket(connection, server_hostname="dvsolutionshn.com") as stream:
            request = (f"POST {path} HTTP/1.1\r\nHost: dvsolutionshn.com\r\n"
                       f"Content-Length: {length}\r\nContent-Type: multipart/form-data; boundary=synthetic-evolution-probe\r\n"
                       "Expect: 100-continue\r\nConnection: close\r\n\r\n")
            stream.sendall(request.encode("ascii"))
            response = b""
            while b"\r\n" not in response and len(response) < 256:
                chunk = stream.recv(256)
                if not chunk:
                    break
                response += chunk
    parts = response.split(b"\r\n", 1)[0].split()
    status = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None
    if status != expected:
        raise OverlayError(f"El límite móvil de evolución no coincide: esperado {expected}, recibido {status}, ruta sintética {path}.")
    return {"path": path, "declared_bytes": length, "status": status, "body_bytes_sent": 0}


def _probe_limits_once():
    # Keep all 114 checks for existing surgery/document aliases, PC limits,
    # certificates and other companies. This verifier never retries a form.
    checks = list(previous.verify_live_limits())
    for slug in SLUGS:
        checks.append(header_probe(_path(slug), MAX_FILES_BYTES + 65536, 100))
        checks.append(header_probe(_path(slug), 201 * 1024 * 1024 + 1, 413))
        checks.append(header_probe(_path(slug, app=False), 26 * 1024 * 1024, 413))
    checks.append(header_probe("/outside_upload_scope/dashboard/clinica/pacientes/1/evolucion/registrar/app/?app=1", 26 * 1024 * 1024, 413))
    return checks


def verify_live_limits():
    deadline = time.monotonic() + 5
    while True:
        try:
            return _probe_limits_once()
        except OverlayError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)
