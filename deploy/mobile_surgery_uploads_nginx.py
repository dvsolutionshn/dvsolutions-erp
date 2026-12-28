"""Narrow nginx change: four exact APP entry routes, never the PC locations."""
import re
import socket
import ssl
import time

try:
    from .inventory_overlay import OverlayError
except ImportError:
    from inventory_overlay import OverlayError


SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")
MAX_FILES_BYTES = 200 * 1024 * 1024
# File bytes remain capped at 200 MiB in JS and Django. The extra MiB is only
# the multipart envelope (CSRF token, appointment fields, names and boundaries).
BODY_LIMIT = "201M"
BEGIN = "    # BEGIN DV_APP_SURGERY_UPLOADS_200M\n"
END = "    # END DV_APP_SURGERY_UPLOADS_200M\n\n"
LOCATION = "location ~ ^/(" + "|".join(SLUGS) + ")/dashboard/citas/app/$"


def _blocks(source):
    """Read brace ranges without treating quoted/comment braces as syntax."""
    stack, blocks, quote, comment, escaped, start = [], [], None, False, False, 0
    comment_only = False
    for index, char in enumerate(source):
        if comment:
            if char == "\n":
                comment = False
                if comment_only:
                    start = index + 1
            continue
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if quote:
            if char == quote:
                quote = None
            continue
        if char in "\"'":
            quote = char
        elif char == "#":
            comment_only = not source[start:index].strip()
            comment = True
        elif char == "{":
            header_start = start
            while header_start < index and source[header_start].isspace():
                header_start += 1
            node = {"start": header_start, "open": index, "header": source[header_start:index].strip(),
                    "parent": stack[-1] if stack else None}
            stack.append(node)
            blocks.append(node)
            start = index + 1
        elif char == "}":
            if not stack:
                raise OverlayError("La configuración Nginx contiene bloques desbalanceados.")
            stack.pop()["end"] = index + 1
            start = index + 1
        elif char == ";":
            start = index + 1
        elif char == "\n" and source[start:index].lstrip().startswith("#"):
            start = index + 1
    if stack or quote or escaped:
        raise OverlayError("La configuración Nginx no está completa.")
    return blocks


def _direct_text(source, node, blocks):
    text = list(source[node["open"] + 1:node["end"] - 1])
    offset = node["open"] + 1
    for child in blocks:
        if child["parent"] is node:
            text[child["start"] - offset:child["end"] - offset] = " " * (child["end"] - child["start"])
    return "".join(text)


def _patch_unmarked(source):
    blocks = _blocks(source)
    servers = []
    for node in blocks:
        if node["parent"] is None and node["header"] == "server":
            direct = _direct_text(source, node, blocks)
            names = re.findall(r"(?m)^\s*server_name\s+([^;]+);", direct)
            if (len(names) == 1 and "dvsolutionshn.com" in names[0].split()
                    and re.search(r"(?m)^\s*listen\s+443\s+ssl\b", direct)):
                servers.append(node)
    if len(servers) != 1:
        raise OverlayError("No hay un único servidor HTTPS de la clínica; no se cambió Nginx.")
    server = servers[0]
    children = [node for node in blocks if node["parent"] is server]
    defaults = [node for node in children if node["header"] == "location /"]
    if len(defaults) != 1:
        raise OverlayError("La ubicación original de la app no es única.")
    if any("dashboard/citas/app" in node["header"] for node in children):
        raise OverlayError("Ya existe una ubicación especial de Citas no revisada.")
    default = defaults[0]
    if any(node["parent"] is default for node in blocks):
        raise OverlayError("La ubicación original contiene bloques adicionales; requiere revisión.")
    body = source[default["open"] + 1:default["end"] - 1]
    if (len(re.findall(r"(?m)^\s*proxy_pass\s+http://127\.0\.0\.1:8001\s*;", body)) != 1
            or re.search(r"\b(client_max_body_size|include|return|rewrite|alias|root)\s", body)
            or re.findall(r"(?m)^\s*proxy_request_buffering\s+([^;]+);", body) not in ([], ["on"])):
        raise OverlayError("El proxy original tiene reglas no revisadas; no se duplicó.")
    if re.findall(r"(?m)^\s*client_max_body_size\s+([^;]+);", _direct_text(source, server, blocks)) != ["25M"]:
        raise OverlayError("El límite original de 25M cambió; se requiere revisión.")
    line_start = source.rfind("\n", 0, default["start"]) + 1
    if source[line_start:default["start"]] != "    ":
        raise OverlayError("La ubicación original tiene formato no revisado.")
    buffering = "" if re.search(r"(?m)^\s*proxy_request_buffering\s+on\s*;", body) else "\n        proxy_request_buffering on;"
    addition = (BEGIN + "    " + LOCATION + " {\n        client_max_body_size " + BODY_LIMIT
                + ";" + buffering + body + "}\n" + END)
    return source[:line_start] + addition + source[line_start:]


def patch_nginx(source):
    if not isinstance(source, str) or "\x00" in source:
        raise OverlayError("La configuración Nginx no es texto válido.")
    if BEGIN not in source and END not in source:
        return _patch_unmarked(source)
    if source.count(BEGIN) != 1 or source.count(END) != 1:
        raise OverlayError("El bloque móvil está incompleto o repetido.")
    start, end = source.index(BEGIN), source.index(END) + len(END)
    if end <= start:
        raise OverlayError("Los marcadores del bloque móvil no están ordenados.")
    original = source[:start] + source[end:]
    if _patch_unmarked(original) != source:
        raise OverlayError("La ubicación móvil existente tiene cambios no revisados.")
    return source


def header_probe(path, length, expected):
    """Check nginx's boundary with Expect; send zero form/file bytes, no auth.

    A 100 response is immediately followed by closing the socket. Buffered
    requests never reach Django. Paths are fixed synthetic, with no patient IDs.
    """
    allowed = {f"/{slug}/dashboard/citas/{suffix}" for slug in SLUGS for suffix in ("", "app/")}
    allowed.add("/outside_upload_scope/dashboard/citas/app/")
    if path not in allowed or not isinstance(length, int) or length <= 0:
        raise OverlayError("Sonda de subida fuera de las rutas fijas autorizadas.")
    context = ssl.create_default_context()
    with socket.create_connection(("127.0.0.1", 443), timeout=5) as connection:
        with context.wrap_socket(connection, server_hostname="dvsolutionshn.com") as stream:
            request = (f"POST {path} HTTP/1.1\r\nHost: dvsolutionshn.com\r\n"
                       f"Content-Length: {length}\r\nContent-Type: multipart/form-data; boundary=synthetic-upload-probe\r\n"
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
        raise OverlayError(f"El límite efectivo Nginx no coincide: esperado {expected}, recibido {status}, ruta fija {path}.")
    return {"path": path, "declared_bytes": length, "status": status, "body_bytes_sent": 0}


def _probe_limits_once():
    checks = []
    for slug in SLUGS:
        checks.append(header_probe(f"/{slug}/dashboard/citas/app/", MAX_FILES_BYTES + 65536, 100))
        checks.append(header_probe(f"/{slug}/dashboard/citas/app/", 201 * 1024 * 1024 + 1, 413))
        checks.append(header_probe(f"/{slug}/dashboard/citas/", 26 * 1024 * 1024, 413))
    checks.append(header_probe("/outside_upload_scope/dashboard/citas/app/", 26 * 1024 * 1024, 413))
    return checks


def verify_live_limits():
    # A graceful nginx reload may leave the first fresh connection on an old
    # worker briefly. Retry ONLY these zero-body, unauthenticated fixed probes;
    # a complete successful pass is required. Never retry a clinical POST.
    deadline = time.monotonic() + 5
    while True:
        try:
            return _probe_limits_once()
        except OverlayError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)
