import gzip
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

UA = "auto-trader/0.1 (paper research)"


def http_bytes(url, params=None, timeout=25, retries=2):
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "application/json, text/csv, */*",
                "Accept-Encoding": "gzip",
            })
            start = time.monotonic()
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                buf = bytearray()
                read1 = getattr(resp, "read1", None)
                while True:
                    rem = timeout - (time.monotonic() - start)
                    if rem <= 0:
                        raise TimeoutError(f"HTTP total timeout {timeout}s exceeded: {url[:80]}")
                    if read1 is not None:
                        chunk = read1(65536)
                    else:
                        chunk = resp.read()
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if read1 is None:
                        break
                data = bytes(buf)
                if resp.headers.get("Content-Encoding", "").lower() == "gzip" or data[:2] == b"\x1f\x8b":
                    data = gzip.decompress(data)
                return data
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.6 * (attempt + 1))
    raise last_err


def get_json(url, params=None, timeout=25):
    raw = http_bytes(url, params=params, timeout=timeout)
    return json.loads(raw.decode("utf-8-sig"))


def get_text(url, timeout=30):
    return http_bytes(url, timeout=timeout).decode("utf-8-sig")


def utc_now():
    return datetime.now(timezone.utc)


def utc_iso():
    return utc_now().strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_iso(s):
    if not s:
        return None
    s = s.strip().replace(" ", "T")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)
