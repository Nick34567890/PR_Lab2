import os
import sys
import socket
import mimetypes
import datetime
import threading
import time
from urllib.parse import unquote, quote
from typing import Optional

PORT = int(os.environ.get("PORT", "8000"))
ALLOWED_EXTENSIONS = {".html", ".png", ".pdf", ".jpg"}

# Points 2+
REQUESTS_PER_SECOND = 10
TIME_WINDOW = 1.0  # seconds
active_requests = 0
active_requests_lock = threading.Lock()
MAX_CONCURRENT_REQUESTS = 10

mimetypes.init()
mimetypes.add_type("application/pdf", ".pdf")
mimetypes.add_type("image/png", ".png")
mimetypes.add_type("image/jpeg", ".jpg")
mimetypes.add_type("text/html; charset=utf-8", ".html")

request_counts = {}
counts_lock = threading.Lock()

request_timestamps = {}
timestamps_lock = threading.Lock()


def human_readable_size(n: int) -> str:
    """Convert bytes to KB/MB/GB for display."""
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def search_file(base_dir: str, target: str) -> Optional[str]:
    """Look for file recursively starting from base_dir."""
    for dirpath, _, filenames in os.walk(base_dir):
        if target in filenames:
            return os.path.join(dirpath, target)
    return None


def send_response(conn, status: str, headers: dict, body: bytes):
    """Send raw HTTP response."""
    head_lines = [f"HTTP/1.1 {status}".encode()]
    for k, v in headers.items():
        head_lines.append(f"{k}: {v}".encode())
    head_lines.append(b"")
    head_lines.append(b"")
    conn.sendall(b"\r\n".join(head_lines) + body)


def is_inside(child: str, parent: str) -> bool:
    """Ensure no path traversal outside root."""
    child_real = os.path.realpath(child)
    parent_real = os.path.realpath(parent)
    try:
        return os.path.commonpath([child_real, parent_real]) == parent_real
    except ValueError:
        return False


#Limits
def check_rate_limit(client_ip: str) -> bool:
    now = time.time()
    with timestamps_lock:
        timestamps = request_timestamps.get(client_ip, [])
        # Keep only timestamps within TIME_WINDOW
        timestamps = [t for t in timestamps if now - t < TIME_WINDOW]

        if len(timestamps) >= REQUESTS_PER_SECOND:
            # Limit exceeded
            request_timestamps[client_ip] = timestamps
            return False

        timestamps.append(now)
        request_timestamps[client_ip] = timestamps
        return True



# --- HTML LISTING ---
def directory_listing(req_path: str, abs_dir: str) -> bytes:
    try:
        items = sorted(os.listdir(abs_dir))
    except OSError:
        return b"<html><body><h1>Forbidden</h1></body></html>"

    html = [
        "<!DOCTYPE html>",
        "<html lang='en'>",
        "<head>",
        "<meta charset='utf-8'/>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'/>",
        f"<title>directory: {req_path}</title>",
        "<style>",
        "*{margin:0;padding:0;box-sizing:border-box}",
        "body{font-family:'Courier New',monospace;background:#0a0a0a;color:#00ff41;padding:40px 20px}",
        ".container{max-width:900px;margin:0 auto}",
        "h1{font-size:2rem;font-weight:300;margin-bottom:10px;letter-spacing:2px}",
        ".subtitle{color:#666;font-size:0.9rem;margin-bottom:30px}",
        "table{width:100%;border-collapse:collapse;margin-top:20px}",
        "th,td{padding:15px;text-align:left;border-bottom:1px solid #1a1a1a}",
        "th{color:#00ff41;font-weight:300;letter-spacing:2px;border-bottom:1px solid #00ff41}",
        "tr:hover{background:#0f0f0f}",
        "a{color:#00ff41;text-decoration:none;transition:all 0.3s}",
        "a:hover{color:#fff;text-shadow:0 0 10px rgba(0,255,65,0.5)}",
        ".up{margin:20px 0;padding:10px;border-left:2px solid #666}",
        ".up a{color:#666}",
        ".up a:hover{color:#00ff41}",
        ".dir::before{content:'[DIR] ';margin-right:8px}",
        ".file::before{content:'[FILE] ';margin-right:8px}",
        ".size{color:#666;font-size:0.85rem}",
        ".modified{color:#666;font-size:0.85rem}",
        "</style>",
        "</head><body>",
        "<div class='container'>",
        f"<h1>// {req_path}</h1>",
        "<div class='subtitle'>Founder: Gancear Nichita(FAF-232)</div>",
    ]

    if req_path != "/":
        parent = req_path.rstrip("/").rsplit("/", 1)[0]
        parent = "/" if not parent else parent + "/"
        html.append(f"<div class='up'><a href='{quote(parent)}'>&larr; parent directory</a></div>")

    # Add hits column header
    html.append("<table><thead><tr><th>name</th><th>size</th><th>modified</th><th>hits</th></tr></thead><tbody>")

    for name in items:
        path = os.path.join(abs_dir, name)
        if os.path.isdir(path):
            href = quote(name) + "/"
            size = "—"
            row_class = "dir"
            hits = ""
        else:
            href = quote(name)
            size = human_readable_size(os.path.getsize(path))
            row_class = "file"
            with counts_lock:
                hits = request_counts.get(path, 0)

        mtime = datetime.datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M")
        html.append(
            f"<tr><td class='{row_class}'><a href='{href}'>{name}</a></td>"
            f"<td class='size'>{size}</td><td class='modified'>{mtime}</td><td>{hits}</td></tr>"
        )

    html.append("</tbody></table></div></body></html>")
    return "\n".join(html).encode("utf-8")


# --- ERROR RESPONSES ---
def respond_301(conn, location: str):
    body = f"<html><body>Moved to <a href='{location}'>{location}</a></body></html>".encode()
    send_response(conn, "301 Moved Permanently", {
        "Location": location,
        "Content-Type": "text/html; charset=utf-8",
        "Content-Length": str(len(body)),
        "Connection": "close",
    }, body)


def respond_404(conn):
    body = """
    <html><head><title>404</title>
    <style>
    * {
        margin: 0;
        padding: 0;
        box-sizing: border-box;
    }
    body {
        background: black;
        color: #00ff00;
        font-family: 'Courier New', monospace;
        overflow: hidden;
        min-height: 100vh;
        display: flex;
        justify-content: center;
        align-items: center;
        flex-direction: column;
        position: relative;
    }
    h1 {
        font-size: 100px;
        text-shadow: 0 0 20px #00ff00;
        z-index: 2;
    }
    p {
        font-size: 24px;
        color: #00cc00;
        margin: 20px;
        z-index: 2;
    }
    a {
        color: #00ff00;
        border: 1px solid #00ff00;
        padding: 10px 20px;
        text-decoration: none;
        margin-top: 20px;
        transition: all 0.3s;
        z-index: 2;
    }
    a:hover {
        background: #00ff00;
        color: black;
        box-shadow: 0 0 15px #00ff00;
    }
    /* Matrix background effect */
    .matrix {
        position: absolute;
        top: 0;
        left: 0;
        width: 100%;
        height: 100%;
        background: black;
        overflow: hidden;
        z-index: 1;
    }
    .matrix::before {
        content: '';
        position: absolute;
        width: 100%;
        height: 100%;
        background: repeating-linear-gradient(
            0deg,
            transparent,
            transparent 2px,
            rgba(0, 255, 0, 0.2) 2px,
            rgba(0, 255, 0, 0.2) 4px
        );
        animation: fall 1s linear infinite;
        opacity: 0.1;
    }
    @keyframes fall {
        0% { transform: translateY(-100%); }
        100% { transform: translateY(100%); }
    }
    </style></head>
    <body>
        <div class="matrix"></div>
        <h1>404</h1>
        <p>File not found in the Matrix...</p>
        <a href="/">return.home()</a>
    </body></html>
    """.encode('utf-8')
    send_response(conn, "404 Not Found", {
        "Content-Type": "text/html; charset=utf-8",
        "Content-Length": str(len(body)),
        "Connection": "close",
    }, body)


def handle_client(conn, addr, root):
    global active_requests

    try:
        client_ip = addr[0]

        # Existing per-client rate limit
        if not check_rate_limit(client_ip):
            body = b"429 Too Many Requests: Rate limit exceeded.\n"
            send_response(conn, "429 Too Many Requests", {
                "Content-Type": "text/plain; charset=utf-8",
                "Content-Length": str(len(body)),
                "Connection": "close",
            }, body)
            return

        # NEW: global concurrent requests limit
        with active_requests_lock:
            if active_requests >= MAX_CONCURRENT_REQUESTS:
                # Respond with 429 and close connection immediately
                body = b"""<!DOCTYPE html><html lang="en">
                <head><title>429 Too Many Requests</title></head>
                <body>
                <h1>429 Too Many Requests</h1>
                <p>Please slow down and try again later.</p>
                </body></html>"""
                send_response(conn, "429 Too Many Requests", {
                    "Content-Type": "text/html; charset=utf-8",
                    "Retry-After": "1",
                    "Content-Length": str(len(body)),
                    "Connection": "close",
                }, body)
                return

            active_requests += 1

        # Existing handling logic here...
        request = conn.recv(4096)
        if not request:
            return
        line = request.split(b"\r\n", 1)[0].decode(errors="replace")
        print(f"{addr}: {line}")

        parts = line.split()
        if len(parts) != 3:
            send_response(conn, "400 Bad Request", {"Connection": "close"}, b"Bad Request")
            return

        method, path, version = parts
        if method != "GET":
            send_response(conn, "405 Method Not Allowed", {"Allow": "GET"}, b"Only GET allowed")
            return

        if not path.startswith("/"):
            path = "/"
        path = unquote(path)
        rel_path = path.lstrip("/")
        abs_path = os.path.realpath(os.path.join(root, rel_path))

        if not is_inside(abs_path, root):
            respond_404(conn)
            return

        if os.path.isdir(abs_path):
            if not path.endswith("/"):
                respond_301(conn, path + "/")
                return
            body = directory_listing(path, abs_path)
            send_response(conn, "200 OK", {
                "Content-Type": "text/html; charset=utf-8",
                "Content-Length": str(len(body)),
                "Connection": "close",
            }, body)
            return

        filename = os.path.basename(rel_path)
        found = search_file(root, filename)
        if not found:
            respond_404(conn)
            return

        abs_path = found

        ext = os.path.splitext(abs_path)[1].lower()
        if ext not in ALLOWED_EXTENSIONS:
            respond_404(conn)
            return

        with counts_lock:
            request_counts[abs_path] = request_counts.get(abs_path, 0) + 1

        with open(abs_path, "rb") as f:
            data = f.read()

        mime = mimetypes.guess_type(abs_path)[0] or "application/octet-stream"
        send_response(conn, "200 OK", {
            "Content-Type": mime,
            "Content-Length": str(len(data)),
            "Connection": "close",
        }, data)

    except Exception as e:
        print(f"Error handling request from {addr}: {e}")

    finally:
        with active_requests_lock:
            active_requests -= 1
        conn.close()


def run_server(root):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", PORT))
        sock.listen(5)
        print(f"Serving at http://localhost:{PORT}/ from {root}")
        while True:
            conn, addr = sock.accept()
            threading.Thread(target=handle_client, args=(conn, addr, root), daemon=True).start()


if __name__ == "__main__":
    root_directory = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.getcwd()
    run_server(root_directory)
