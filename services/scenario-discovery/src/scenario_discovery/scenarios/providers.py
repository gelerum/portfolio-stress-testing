import json
import os
import ssl
import time
import uuid
from pathlib import Path
from urllib.request import Request, urlopen

_token = ""
_expires = 0


def configure(path):
    if not path.exists():
        return
    entries = [line.strip() for line in path.read_text(encoding="utf-8-sig").splitlines()
               if line.strip() and not line.lstrip().startswith("#")]
    if len(entries) != 1:
        raise ValueError("В providers.local оставьте одну активную строку")
    name, _, value = entries[0].partition("=")
    if name == "GIGACHAT_CREDENTIALS":
        key = os.getenv(name) if value == "@env" else value
        if not key:
            raise ValueError("Задайте GIGACHAT_CREDENTIALS для выбранного провайдера")
        os.environ[name] = key
    elif name != "CODEX" or value != "gateway":
        raise ValueError("Неизвестная настройка в providers.local")
    os.environ["DISCOVERY_PROVIDER"] = "gigachat" if name == "GIGACHAT_CREDENTIALS" else "codex"


def giga_request(payload):
    global _token, _expires
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=os.getenv("GIGACHAT_CA_BUNDLE") or
                                  str(Path(__file__).with_name("russian_trusted_root_ca.pem")))
    if time.time() + 60 >= _expires:
        req = Request("https://ngw.devices.sberbank.ru:9443/api/v2/oauth",
                      data=b"scope=GIGACHAT_API_PERS", headers={
                          "Authorization": "Basic " + os.environ["GIGACHAT_CREDENTIALS"],
                          "RqUID": str(uuid.uuid4()), "Content-Type": "application/x-www-form-urlencoded"})
        with urlopen(req, timeout=30, context=context) as response:
            auth = json.load(response)
        _token, _expires = auth["access_token"], auth["expires_at"] / 1000
    schema = payload["response_format"]["json_schema"]
    body = {"model": os.getenv("GIGACHAT_MODEL", "GigaChat-2"), "messages": payload["messages"],
            "functions": [{"name": schema["name"], "description": "Вернуть сценарии", "parameters": schema["schema"]}],
            "function_call": {"name": schema["name"]}}
    req = Request("https://gigachat.devices.sberbank.ru/api/v1/chat/completions",
                  data=json.dumps(body, ensure_ascii=False).encode(), headers={
                      "Content-Type": "application/json", "Authorization": "Bearer " + _token})
    with urlopen(req, timeout=120, context=context) as response:
        choice = json.load(response)["choices"][0]
    if choice.get("finish_reason") in {"blacklist", "content_filter"}:
        return choice
    call = choice["message"].get("function_call")
    if not call:
        content = choice["message"].get("content", "").strip()
        if content.startswith("```") and content.endswith("```"):
            content = content.split("\n", 1)[-1][:-3].strip()
        return {"message": {"content": content}}
    args = call["arguments"]
    return {"message": {"content": args if isinstance(args, str) else json.dumps(args)}}
