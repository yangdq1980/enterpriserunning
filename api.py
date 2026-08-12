"""极简 HTTP 客户端（标准库），供生成器与各 Agent 通过 API 调用三套系统。"""
import json
import urllib.request
import urllib.error


def _req(method, url, data=None):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            return {"error": str(e)}
    except Exception as e:
        return {"error": str(e)}


def get(url):
    return _req("GET", url)


def post(url, data=None):
    return _req("POST", url, data)


def patch(url, data=None):
    return _req("PATCH", url, data)
