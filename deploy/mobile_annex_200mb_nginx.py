"""Add 201M only to dedicated four-clinic document APP aliases.

The reviewed 501M surgery block and the 25M default/PC proxy are prerequisites
and remain byte-for-byte unchanged. Clinical permissions stay in Django.
"""
import re
import time

try:
    from . import mobile_surgery_uploads_nginx as original
    from . import mobile_upload_completion_nginx as previous
except ImportError:
    import mobile_surgery_uploads_nginx as original
    import mobile_upload_completion_nginx as previous


OverlayError = original.OverlayError
SLUGS = original.SLUGS
CATEGORIES = ("laboratorio", "radiologico", "documento", "remision", "detalle_remision")
MAX_FILES_BYTES = 200 * 1024 * 1024
BODY_LIMIT = "201M"
BEGIN = "    # BEGIN DV_APP_ANNEX_UPLOADS_200M\n"
END = "    # END DV_APP_ANNEX_UPLOADS_200M\n\n"
LOCATION = ("location ~ ^/(" + "|".join(SLUGS) + ")/dashboard/clinica/pacientes/[0-9]+/"
            "(?:examenes/subir/app/|consentimientos/subir/app/|documentos/(?:"
            + "|".join(CATEGORIES) + ")/subir/app/)$")
# The active release already routes private clinical media through its guarded
# reader. This exact anchored /media/ pattern cannot overlap a clinic APP URL;
# retain its entire block unchanged rather than mistaking 'pacientes/' for an
# existing upload location. Do not exempt arbitrary media regexes/alternations.
PRIVATE_MEDIA_LOCATION = (
    "location ~ ^/media/(clinica/(pacientes/evolucion|examenes|documentos|consentimientos)/|crm/citas/cirugias/)"
)


def _patch_unmarked(source):
    # Require the existing 500M publication, not an old or unmarked proxy.
    if (source.count(previous.BEGIN) != 1 or source.count(previous.END) != 1
            or previous.patch_nginx(source) != source):
        raise OverlayError("Falta el proxy de cirugía 500M revisado; no se amplió Nginx.")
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
    for node in children:
        if node["header"] == PRIVATE_MEDIA_LOCATION:
            continue
        if any(token in node["header"] for token in ("dashboard/clinica", "pacientes/", "subir/app")):
            raise OverlayError("Ya existe una ubicación clínica de subidas no revisada.")
    default = defaults[0]
    if any(node["parent"] is default for node in blocks):
        raise OverlayError("El proxy original contiene bloques adicionales.")
    body = source[default["open"] + 1:default["end"] - 1]
    # These checks intentionally mirror the original, strict proxy policy.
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
    # This precedes other regex locations, while preserving every old byte,
    # including the complete reviewed surgery block and original location /.
    insertion = source.index(previous.BEGIN)
    return source[:insertion] + addition + source[insertion:]


def patch_nginx(source):
    if not isinstance(source, str) or "\x00" in source:
        raise OverlayError("La configuración Nginx no es texto válido.")
    if BEGIN not in source and END not in source:
        return _patch_unmarked(source)
    if source.count(BEGIN) != 1 or source.count(END) != 1:
        raise OverlayError("El bloque APP documental 200M está parcial o repetido.")
    start, end = source.index(BEGIN), source.index(END) + len(END)
    if end <= start:
        raise OverlayError("Los marcadores documentales no están ordenados.")
    baseline = source[:start] + source[end:]
    if _patch_unmarked(baseline) != source:
        raise OverlayError("El bloque documental existente contiene cambios no revisados.")
    return source


def _aliases(slug):
    prefix = f"/{slug}/dashboard/clinica/pacientes/1/"
    return [prefix + "examenes/subir/app/", prefix + "consentimientos/subir/app/",
            *(prefix + "documentos/" + category + "/subir/app/" for category in CATEGORIES)]


def _fixed_probe_paths():
    aliases = {path for slug in SLUGS for path in _aliases(slug)}
    paths = {path + "?app=1" for path in aliases}
    paths.update(path.removesuffix("app/") for path in aliases)
    for slug in SLUGS:
        paths.add(f"/{slug}/dashboard/clinica/pacientes/1/documentos/incapacidad/subir/app/")
        paths.add(f"/{slug}/dashboard/clinica/pacientes/1/evolucion/registrar/")
        paths.add(f"/{slug}/dashboard/clinica/recetas/manuales/crear/")
        paths.add(f"/{slug}/dashboard/facturacion/")
    paths.add("/outside_upload_scope/dashboard/clinica/pacientes/1/examenes/subir/app/")
    return paths


def header_probe(path, length, expected):
    """Fixed synthetic ID 1, zero body/auth, and buffered APP request only.

    Unlike a form POST, the connection closes immediately after an interim 100;
    no patient lookup or application request is performed by these probes.
    """
    if (path not in _fixed_probe_paths() or not isinstance(length, int)
            or isinstance(length, bool) or length <= 0 or expected not in {100, 413}):
        raise OverlayError("Sonda documental fuera de las rutas sintéticas autorizadas.")
    context = original.ssl.create_default_context()
    with original.socket.create_connection(("127.0.0.1", 443), timeout=5) as connection:
        with context.wrap_socket(connection, server_hostname="dvsolutionshn.com") as stream:
            request = (f"POST {path} HTTP/1.1\r\nHost: dvsolutionshn.com\r\n"
                       f"Content-Length: {length}\r\nContent-Type: multipart/form-data; boundary=synthetic-annex-probe\r\n"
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
        raise OverlayError(f"El límite documental efectivo no coincide: esperado {expected}, recibido {status}, ruta sintética {path}.")
    return {"path": path, "declared_bytes": length, "status": status, "body_bytes_sent": 0}


def _probe_limits_once():
    checks = []
    # Recheck all thirteen original 500M/25M safeguards, without changing the
    # historical verifier or its fixed-path whitelist.
    for slug in SLUGS:
        checks.append(original.header_probe(f"/{slug}/dashboard/citas/app/", previous.MAX_FILES_BYTES + 65536, 100))
        checks.append(original.header_probe(f"/{slug}/dashboard/citas/app/", 501 * 1024 * 1024 + 1, 413))
        checks.append(original.header_probe(f"/{slug}/dashboard/citas/", 26 * 1024 * 1024, 413))
    checks.append(original.header_probe("/outside_upload_scope/dashboard/citas/app/", 26 * 1024 * 1024, 413))
    for slug in SLUGS:
        for path in _aliases(slug):
            checks.append(header_probe(path + "?app=1", MAX_FILES_BYTES + 65536, 100))
            checks.append(header_probe(path + "?app=1", 201 * 1024 * 1024 + 1, 413))
            checks.append(header_probe(path.removesuffix("app/"), 26 * 1024 * 1024, 413))
        checks.append(header_probe(f"/{slug}/dashboard/clinica/pacientes/1/documentos/incapacidad/subir/app/", 26 * 1024 * 1024, 413))
        checks.append(header_probe(f"/{slug}/dashboard/clinica/pacientes/1/evolucion/registrar/", 26 * 1024 * 1024, 413))
        checks.append(header_probe(f"/{slug}/dashboard/clinica/recetas/manuales/crear/", 26 * 1024 * 1024, 413))
        checks.append(header_probe(f"/{slug}/dashboard/facturacion/", 26 * 1024 * 1024, 413))
    checks.append(header_probe("/outside_upload_scope/dashboard/clinica/pacientes/1/examenes/subir/app/", 26 * 1024 * 1024, 413))
    return checks


def verify_live_limits():
    # Retry only complete passes of unauthenticated zero-body header probes.
    # Never retry a clinical upload or inspect a patient's records.
    deadline = time.monotonic() + 5
    while True:
        try:
            return _probe_limits_once()
        except OverlayError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)
