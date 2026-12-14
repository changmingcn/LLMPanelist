"""Optional adapter for an explicitly configured HTTPS chat-completions gateway."""
import http.client
import json
import os
import sys
from urllib.parse import urlsplit

FAMILIES = ("anthropic", "openai", "google")


def complete(family, packet):
    if family not in FAMILIES:
        raise ValueError("unknown family")
    url = urlsplit(os.environ["PANEL_CHAT_URL"])
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.query or
            url.fragment or url.path in ("", "/")):
        raise ValueError("PANEL_CHAT_URL requires a full HTTPS endpoint without credentials, query or fragment")
    models = {f: os.environ["PANEL_MODEL_" + f.upper()].strip() for f in FAMILIES}
    if len(set(models.values())) != 3 or not all(models.values()):
        raise ValueError("configure three different models")
    if not os.environ["PANEL_CHAT_KEY"].strip():
        raise ValueError("empty gateway credential")
    request = {"model": models[family], "messages": [
        {"role": "system", "content": packet["instructions"]},
        {"role": "user", "content": json.dumps({"files": packet["files"]}, ensure_ascii=False)}]}
    conn = http.client.HTTPSConnection(url.hostname, port=url.port, timeout=900)
    try:
        conn.request("POST", url.path, body=json.dumps(request).encode(), headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + os.environ["PANEL_CHAT_KEY"]})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("gateway HTTP " + str(response.status))
        item = json.loads(response.read())["choices"][0]
        content = item["message"]["content"]
        if item.get("finish_reason") not in (None, "stop") or not isinstance(content, str) or not content.strip():
            raise ValueError("gateway returned an incomplete answer")
        return content
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        answer = complete(sys.argv[1], json.load(sys.stdin))
    except Exception as error:
        # A gateway error or a malformed header can include credentials or private text.
        sys.exit(f"Chat adapter failed ({type(error).__name__}). Check gateway configuration and response format.")
    sys.stdout.buffer.write(answer.encode())
