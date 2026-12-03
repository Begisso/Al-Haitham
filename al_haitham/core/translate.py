"""AI translation engines (internet required). No Qt here: also used in job processes.

Engines
  * google  - Google's neural translation web endpoint, no key needed (default)
  * claude  - Anthropic Claude via the official SDK, needs an API key
  * deepl   - DeepL API, needs an API key (free ":fx" keys are detected)
"""
from __future__ import annotations

import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

LANGUAGES: list[tuple[str, str]] = [
    ("auto", "Detect language"), ("en", "English"), ("ar", "Arabic"), ("ru", "Russian"), ("uz", "Uzbek"),
    ("tr", "Turkish"), ("de", "German"), ("fr", "French"), ("es", "Spanish"), ("it", "Italian"),
    ("pt", "Portuguese"), ("zh-CN", "Chinese (Simplified)"), ("zh-TW", "Chinese (Traditional)"),
    ("ja", "Japanese"), ("ko", "Korean"), ("hi", "Hindi"), ("fa", "Persian"), ("ur", "Urdu"),
    ("uk", "Ukrainian"), ("kk", "Kazakh"), ("ky", "Kyrgyz"), ("tg", "Tajik"), ("tk", "Turkmen"),
    ("az", "Azerbaijani"), ("pl", "Polish"), ("nl", "Dutch"), ("sv", "Swedish"), ("cs", "Czech"),
    ("el", "Greek"), ("he", "Hebrew"), ("id", "Indonesian"), ("ms", "Malay"), ("vi", "Vietnamese"),
    ("th", "Thai"), ("bn", "Bengali"), ("ro", "Romanian"), ("hu", "Hungarian"), ("fi", "Finnish"),
    ("da", "Danish"), ("no", "Norwegian"), ("bg", "Bulgarian"), ("sr", "Serbian"), ("hr", "Croatian"),
    ("sk", "Slovak"), ("sl", "Slovenian"), ("lt", "Lithuanian"), ("lv", "Latvian"), ("et", "Estonian"),
    ("ka", "Georgian"), ("hy", "Armenian"), ("sw", "Swahili"), ("ta", "Tamil"), ("te", "Telugu"),
    ("mr", "Marathi"), ("ps", "Pashto"), ("mn", "Mongolian"), ("af", "Afrikaans"), ("sq", "Albanian"),
    ("am", "Amharic"), ("be", "Belarusian"), ("ca", "Catalan"), ("fil", "Filipino"), ("gl", "Galician"),
    ("gu", "Gujarati"), ("ha", "Hausa"), ("is", "Icelandic"), ("ga", "Irish"), ("kn", "Kannada"),
    ("km", "Khmer"), ("ku", "Kurdish"), ("lo", "Lao"), ("mk", "Macedonian"), ("ml", "Malayalam"),
    ("mt", "Maltese"), ("my", "Burmese"), ("ne", "Nepali"), ("pa", "Punjabi"), ("si", "Sinhala"),
    ("so", "Somali"), ("ug", "Uyghur"), ("cy", "Welsh"), ("yo", "Yoruba"), ("zu", "Zulu"),
]
LANG_NAMES = dict(LANGUAGES)
RTL = {"ar", "fa", "he", "ur", "ps", "ug", "ku"}

ENGINES = [("google", "Google Neural MT (free, no key)"),
           ("claude", "Claude AI (Anthropic API key)"),
           ("deepl", "DeepL (API key)")]

DEFAULT_CLAUDE_MODEL = "claude-opus-5-5"
CLAUDE_MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"]


class TranslationError(Exception):
    pass


class OfflineError(TranslationError):
    pass


_ssl_ctx = None


def ssl_context() -> ssl.SSLContext:
    """Use the operating system's certificate store (works behind corporate TLS proxies)."""
    global _ssl_ctx
    if _ssl_ctx is None:
        try:
            import truststore
            _ssl_ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        except Exception:
            _ssl_ctx = ssl.create_default_context()
    return _ssl_ctx


def is_online(timeout: float = 3.0) -> bool:
    for host in ("translate.googleapis.com", "www.google.com", "1.1.1.1"):
        try:
            with socket.create_connection((host, 443), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def _http(url: str, data: dict | list | None = None, headers: dict | None = None, timeout: float = 30.0,
          method: str | None = None) -> bytes:
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data, doseq=True).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    req.add_header("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Al-Haitham")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise TranslationError(f"HTTP {e.code}: {detail or e.reason}") from e
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
        raise OfflineError("No internet connection - translation needs to be online.") from e


def split_long(text: str, limit: int) -> list[str]:
    """Split text at paragraph, then sentence, then word boundaries into chunks <= limit."""
    if len(text) <= limit:
        return [text]
    chunks, cur = [], ""
    for para in text.split("\n"):
        piece = para + "\n"
        if len(piece) > limit:
            sentences = []
            buf = ""
            for part in piece.replace(". ", ".\x00").split("\x00"):
                if len(buf) + len(part) > limit and buf:
                    sentences.append(buf)
                    buf = ""
                while len(part) > limit:
                    cut = part.rfind(" ", 0, limit)
                    cut = cut if cut > 0 else limit
                    sentences.append(part[:cut])
                    part = part[cut:]
                buf += part
            if buf:
                sentences.append(buf)
        else:
            sentences = [piece]
        for s in sentences:
            if len(cur) + len(s) > limit and cur:
                chunks.append(cur)
                cur = ""
            cur += s
    if cur:
        chunks.append(cur)
    if chunks and not text.endswith("\n"):
        chunks[-1] = chunks[-1][:-1] if chunks[-1].endswith("\n") else chunks[-1]
    return chunks


class Engine:
    name = "base"

    def translate(self, text: str, target: str, source: str = "auto") -> str:
        return self.translate_batch([text], target, source)[0]

    def translate_batch(self, texts: list[str], target: str, source: str = "auto", progress=None) -> list[str]:
        raise NotImplementedError

    def detect_last(self) -> str | None:
        return None


class GoogleEngine(Engine):
    name = "google"
    URL = "https://translate.googleapis.com/translate_a/single"

    def __init__(self):
        self._detected = None

    def _one(self, text: str, target: str, source: str) -> str:
        if not text.strip():
            return text
        out = []
        for chunk in split_long(text, 4500):
            params = {"client": "gtx", "sl": source or "auto", "tl": target, "dt": "t", "ie": "UTF-8", "oe": "UTF-8"}
            url = self.URL + "?" + urllib.parse.urlencode(params)
            for attempt in range(4):
                try:
                    raw = _http(url, {"q": chunk}, {"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"})
                    break
                except TranslationError as e:
                    if isinstance(e, OfflineError) or attempt == 3 or "HTTP 4" in str(e) and "429" not in str(e):
                        raise
                    time.sleep(1.5 * (attempt + 1))
            data = json.loads(raw.decode("utf-8"))
            out.append("".join(seg[0] for seg in (data[0] or []) if seg and seg[0]))
            if len(data) > 2 and isinstance(data[2], str):
                self._detected = data[2]
        return "".join(out)

    def translate_batch(self, texts, target, source="auto", progress=None):
        results = [""] * len(texts)
        done = 0
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {pool.submit(self._one, t, target, source): i for i, t in enumerate(texts)}
            for fut in futs:
                i = futs[fut]
                results[i] = fut.result()
                done += 1
                if progress:
                    progress(done, len(texts))
        return results

    def detect_last(self):
        return self._detected


class ClaudeEngine(Engine):
    """Translation with Claude through the official Anthropic SDK."""
    name = "claude"

    def __init__(self, api_key: str, model: str = DEFAULT_CLAUDE_MODEL, effort: str = "low"):
        if not api_key:
            raise TranslationError("Claude needs an Anthropic API key (Settings > Translation).")
        import anthropic
        from anthropic import DefaultHttpxClient
        self.anthropic = anthropic
        self.model = model or DEFAULT_CLAUDE_MODEL
        self.effort = effort or "low"
        self.client = anthropic.Anthropic(
            api_key=api_key, max_retries=3, timeout=180.0,
            http_client=DefaultHttpxClient(verify=ssl_context()))

    def _system(self, target: str, source: str) -> str:
        tgt = LANG_NAMES.get(target, target)
        src = "" if source in ("", "auto") else f" The source language is {LANG_NAMES.get(source, source)}."
        return (f"You are a professional translator. Translate the text you are given into {tgt}.{src} "
                "Preserve the meaning, tone, line breaks, numbering, numbers, URLs, code and proper nouns. "
                "Do not add explanations, notes or quotation marks; output only the translation.")

    def _request(self, **kwargs):
        params = dict(model=self.model, max_tokens=16000, **kwargs)
        oc = params.setdefault("output_config", {})
        oc["effort"] = self.effort
        if self.model.startswith("claude-haiku"):
            # Haiku has no server-side refusal fallback.
            return self.client.messages.create(**params)
        return self.client.beta.messages.create(
            betas=["server-side-fallback-2026-07-01"], fallbacks="default", **params)

    def _call(self, **kwargs):
        a = self.anthropic
        try:
            resp = self._request(**kwargs)
        except a.AuthenticationError as e:
            raise TranslationError("The Anthropic API key was rejected - check it in Settings.") from e
        except a.PermissionDeniedError as e:
            raise TranslationError("This API key has no access to the selected Claude model.") from e
        except a.NotFoundError as e:
            raise TranslationError(f"Model not found: {self.model}") from e
        except a.RateLimitError as e:
            raise TranslationError("Claude rate limit reached - try again in a moment.") from e
        except a.APIStatusError as e:
            raise TranslationError(f"Claude API error {e.status_code}: {e.message}") from e
        except a.APIConnectionError as e:
            raise OfflineError("No internet connection - translation needs to be online.") from e
        if resp.stop_reason == "refusal":
            raise TranslationError("Claude declined to translate this text.")
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        return resp, text

    def translate(self, text, target, source="auto"):
        if not text.strip():
            return text
        out = []
        for chunk in split_long(text, 12000):
            _, t = self._call(system=self._system(target, source),
                              messages=[{"role": "user", "content": chunk}])
            out.append(t)
        return "\n".join(out) if len(out) > 1 else (out[0] if out else "")

    def _group(self, texts, target, source):
        schema = {"type": "object",
                  "properties": {"translations": {"type": "array", "items": {"type": "string"}}},
                  "required": ["translations"], "additionalProperties": False}
        system = self._system(target, source) + (
            " You will receive a JSON object with a 'segments' array. Translate every segment independently "
            "and return {\"translations\": [...]} with exactly the same number of strings, in the same order. "
            "Keep empty or whitespace-only segments unchanged.")
        resp, raw = self._call(system=system,
                               messages=[{"role": "user", "content": json.dumps({"segments": texts}, ensure_ascii=False)}],
                               output_config={"format": {"type": "json_schema", "schema": schema}})
        if resp.stop_reason == "max_tokens" and len(texts) > 1:
            mid = len(texts) // 2
            return self._group(texts[:mid], target, source) + self._group(texts[mid:], target, source)
        try:
            out = json.loads(raw)["translations"]
        except (ValueError, KeyError, TypeError):
            out = None
        if not isinstance(out, list) or len(out) != len(texts):
            return [self.translate(t, target, source) for t in texts]
        return [str(x) for x in out]

    def translate_batch(self, texts, target, source="auto", progress=None):
        groups, cur, size = [], [], 0
        for i, t in enumerate(texts):
            if cur and (size + len(t) > 6000 or len(cur) >= 60):
                groups.append(cur)
                cur, size = [], 0
            cur.append(i)
            size += len(t)
        if cur:
            groups.append(cur)
        results = [""] * len(texts)
        done = 0
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = [(g, pool.submit(self._group, [texts[i] for i in g], target, source)) for g in groups]
            for g, fut in futs:
                for i, tr in zip(g, fut.result()):
                    results[i] = tr
                done += len(g)
                if progress:
                    progress(done, len(texts))
        return results


class DeepLEngine(Engine):
    name = "deepl"

    def __init__(self, api_key: str):
        if not api_key:
            raise TranslationError("DeepL needs an API key (Settings > Translation).")
        self.key = api_key
        host = "api-free.deepl.com" if api_key.endswith(":fx") else "api.deepl.com"
        self.url = f"https://{host}/v2/translate"

    @staticmethod
    def _target(code: str) -> str:
        return {"en": "EN-US", "pt": "PT-BR", "zh-CN": "ZH-HANS", "zh-TW": "ZH-HANT"}.get(code, code.upper())

    def translate_batch(self, texts, target, source="auto", progress=None):
        results = list(texts)
        idx = [i for i, t in enumerate(texts) if t.strip()]
        for start in range(0, len(idx), 40):
            part = idx[start:start + 40]
            data = [("text", texts[i]) for i in part] + [("target_lang", self._target(target))]
            if source and source != "auto":
                data.append(("source_lang", source.split("-")[0].upper()))
            raw = _http(self.url, data, {"Authorization": f"DeepL-Auth-Key {self.key}",
                                         "Content-Type": "application/x-www-form-urlencoded"})
            tr = json.loads(raw.decode("utf-8")).get("translations", [])
            for i, t in zip(part, tr):
                results[i] = t.get("text", "")
            if progress:
                progress(min(len(idx), start + 40), len(idx))
        return results


def make_engine(cfg: dict) -> Engine:
    """cfg: {'engine': 'google'|'claude'|'deepl', 'claude_key', 'claude_model', 'claude_effort', 'deepl_key'}"""
    name = (cfg or {}).get("engine", "google")
    if name == "claude":
        return ClaudeEngine(cfg.get("claude_key", ""), cfg.get("claude_model") or DEFAULT_CLAUDE_MODEL,
                            cfg.get("claude_effort") or "low")
    if name == "deepl":
        return DeepLEngine(cfg.get("deepl_key", ""))
    return GoogleEngine()
