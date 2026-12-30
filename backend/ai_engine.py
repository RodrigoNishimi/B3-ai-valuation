from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import math
import os
import re
import socket
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from backend.database import (
    delete_expired_db_caches,
    is_db_cache_enabled,
    read_db_market_cache,
    write_db_market_cache,
)
from backend.public_intel import (
    format_public_intel_for_prompt,
    get_batch_ranking_intel,
    get_stock_public_intel,
)
from backend.storage import ensure_directory, read_json_file, scrub_secrets, write_json_file
from backend.time_utils import fmt_brt_datetime, today_brt_iso
from backend.valuation import format_pt_num, get_quant_ai_assessment, parse_pt_number

_SAFE_MODEL_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
_SAFE_GENERIC_MODEL_RE = re.compile(r"^[a-zA-Z0-9._:/-]{1,120}$")


def _is_cloud_env() -> bool:
    db_url = os.getenv("DATABASE_URL", "").strip().lower()
    return os.getenv("VERCEL") == "1" or db_url.startswith(("postgres://", "postgresql://"))


def validate_ollama_url(url: str) -> str:
    raw = str(url or "").strip().rstrip("/")
    if not raw:
        raw = "http://localhost:11434"
    if _is_cloud_env():
        raise ValueError("Provedor Ollama local não está disponível no ambiente em nuvem.")
    parsed = urlparse(raw)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost"):
        raise ValueError("URL do Ollama permitida apenas em http://localhost:<porta> ou http://127.0.0.1:<porta>.")
    if parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("URL do Ollama inválida.")
    port = parsed.port or 11434
    if port < 1 or port > 65535:
        raise ValueError("Porta do Ollama inválida.")
    return f"http://{parsed.hostname}:{port}"


def validate_webhook_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("Webhook URL deve usar HTTPS e hostname válido.")
    if parsed.username or parsed.password:
        raise ValueError("Webhook URL não pode conter credenciais embutidas.")
    host = parsed.hostname
    if host.lower() == "localhost" or host.lower().endswith((".local", ".internal")):
        raise ValueError("Webhook URL não pode apontar para hosts locais ou internos.")
    try:
        ip_literal = ipaddress.ip_address(host)
        if not ip_literal.is_global:
            raise ValueError("Webhook URL não pode apontar para endereços IP privados ou locais.")
    except ValueError as exc:
        if "privados" in str(exc):
            raise
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
        except OSError as dns_exc:
            raise ValueError("Não foi possível resolver o hostname do webhook.") from dns_exc
        if not infos:
            raise ValueError("Hostname do webhook inválido.")
        for info in infos:
            ip_str = info[4][0]
            ip_obj = ipaddress.ip_address(ip_str)
            if not ip_obj.is_global:
                raise ValueError("Webhook URL resolveu para endereço IP privado ou reservado.")
    return raw


def get_gemini_request_settings(
    model: str,
    base_max_tokens: int = 700,
    thinking_level: str = "",
) -> dict[str, Any]:
    m = re.sub(r"^models/", "", str(model or "").strip())
    req_lvl = str(thinking_level or "").strip().upper()

    if re.match(r"^gemini-(4-)?helium$", m, flags=re.IGNORECASE):
        lvl = req_lvl if (req_lvl and req_lvl != "AUTO") else "XHIGH"
        if lvl == "XHIGH":
            max_tok = max(base_max_tokens, 24576)
        elif lvl == "HIGH":
            max_tok = max(base_max_tokens, 16384)
        elif lvl == "MEDIUM":
            max_tok = max(base_max_tokens, 8192)
        else:
            max_tok = max(base_max_tokens, 4096)
        t_out = 120 if lvl in {"XHIGH", "HIGH"} else 60
        return {"model": m, "thinkingLevel": lvl, "timeoutSec": t_out, "maxOutputTokens": max_tok}

    if "flash-lite" in m.lower():
        lvl = req_lvl if (req_lvl and req_lvl != "AUTO") else "MINIMAL"
        return {"model": m, "thinkingLevel": lvl, "timeoutSec": 25, "maxOutputTokens": base_max_tokens}

    if re.match(r"^gemini-4", m, flags=re.IGNORECASE):
        lvl = req_lvl if (req_lvl and req_lvl != "AUTO") else "LOW"
        is_high = lvl in {"XHIGH", "HIGH"}
        return {
            "model": m,
            "thinkingLevel": lvl,
            "timeoutSec": 140 if is_high else 110,
            "maxOutputTokens": max(base_max_tokens, 16384 if is_high else 4096),
        }

    if re.match(r"^gemini-3", m, flags=re.IGNORECASE):
        lvl = req_lvl if (req_lvl and req_lvl != "AUTO") else "LOW"
        return {"model": m, "thinkingLevel": lvl, "timeoutSec": 60, "maxOutputTokens": max(base_max_tokens, 2048)}

    return {
        "model": m,
        "thinkingLevel": req_lvl if (req_lvl and req_lvl != "AUTO") else None,
        "timeoutSec": 35,
        "maxOutputTokens": base_max_tokens,
    }


def get_gemini_fallback_chain(requested_model: str = "", allow_fallback: bool = False) -> list[str]:
    m = re.sub(r"^models/", "", str(requested_model or "").strip()) or "gemini-helium"
    candidates = [m]
    if allow_fallback:
        for fb in ("gemini-4-helium", "gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-flash-lite-latest"):
            if fb not in candidates:
                candidates.append(fb)
    return candidates


def extract_gemini_text(response: dict[str, Any] | None) -> str | None:
    if not isinstance(response, dict):
        return None
    cands = response.get("candidates")
    if not isinstance(cands, list) or not cands:
        return None
    parts = ((cands[0] or {}).get("content") or {}).get("parts") or []
    texts: list[str] = []
    for p in parts:
        if not isinstance(p, dict):
            continue
        if p.get("thought") is True:
            continue
        t = p.get("text")
        if t and str(t).strip():
            texts.append(str(t).strip())
    return "\n".join(texts).strip() if texts else None


def format_http_error_pt(
    status_code: int | None = None,
    api_msg: str = "",
    exc_msg: str = "",
    timeout_sec: int = 25,
    model_name: str = "",
) -> str:
    m_tag = f" no modelo {model_name}" if model_name else ""
    if status_code == 503 or re.search(r"high demand|UNAVAILABLE", api_msg, flags=re.IGNORECASE):
        return (
            f"Modelo {model_name} temporariamente sobrecarregado no Google (HTTP 503 — alta demanda). "
            "Sua cota diária (RPD) não foi consumida; tente novamente em instantes ou ative o fallback automático nas configurações."
        )
    if status_code == 429:
        return f"Limite do plano gratuito atingido (HTTP 429){m_tag}. Aguarde alguns segundos e tente novamente."
    if status_code in (401, 403):
        return f"Chave de API inválida ou sem permissão (HTTP {status_code}){m_tag}."
    if status_code == 404:
        return f"Modelo indisponível na API Gemini (HTTP 404){m_tag}."
    if status_code == 400 and api_msg:
        return f"Requisição inválida (HTTP 400){m_tag}: {api_msg}"
    if re.search(r"tempo limite|timed out|timeout|fechada|closed", exc_msg, flags=re.IGNORECASE):
        return f"Tempo limite excedido ({timeout_sec}s){m_tag}."
    if api_msg:
        return f"Erro HTTP {status_code}{m_tag}: {api_msg}"
    return f"Erro de comunicação{m_tag}: {exc_msg}"


async def invoke_gemini_generate(
    api_key: str,
    model: str,
    prompt: str,
    max_output_tokens: int = 700,
    temperature: float = 0.35,
    thinking_level: str = "",
    use_thinking_config: bool = True,
    retry_on_503: int = 3,
    retry_on_empty: int = 1,
    attempt_503: int = 0,
) -> dict[str, Any]:
    settings = get_gemini_request_settings(model, base_max_tokens=max_output_tokens, thinking_level=thinking_level)
    if not _SAFE_MODEL_RE.fullmatch(settings["model"]):
        raise RuntimeError(f"Nome de modelo Gemini inválido: {settings['model']}")
    gen_cfg: dict[str, Any] = {
        "temperature": temperature,
        "maxOutputTokens": settings["maxOutputTokens"],
    }
    if use_thinking_config and settings["thinkingLevel"]:
        gen_cfg["thinkingConfig"] = {"thinkingLevel": settings["thinkingLevel"]}

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": gen_cfg,
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{settings['model']}:generateContent"
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json; charset=utf-8"}
    timeout_sec = int(settings["timeoutSec"])

    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(float(timeout_sec))) as client:
            resp = await client.post(url, headers=headers, json=payload)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)

        if resp.status_code >= 400:
            api_msg = ""
            try:
                err_json = resp.json()
                api_msg = str(((err_json.get("error") or {}).get("message")) or "")
            except Exception:
                api_msg = resp.text[:400]
            ex_msg = format_http_error_pt(
                status_code=resp.status_code,
                api_msg=api_msg,
                timeout_sec=timeout_sec,
                model_name=settings["model"],
            )
            if use_thinking_config and resp.status_code == 400 and "thinking" in ex_msg.lower():
                if settings["thinkingLevel"] == "XHIGH":
                    return await invoke_gemini_generate(
                        api_key, settings["model"], prompt, max_output_tokens, temperature,
                        "HIGH", True, retry_on_503, retry_on_empty, attempt_503,
                    )
                if settings["thinkingLevel"] == "HIGH":
                    return await invoke_gemini_generate(
                        api_key, settings["model"], prompt, max_output_tokens, temperature,
                        "LOW", True, retry_on_503, retry_on_empty, attempt_503,
                    )
                return await invoke_gemini_generate(
                    api_key, settings["model"], prompt, max_output_tokens, temperature,
                    "", False, retry_on_503, retry_on_empty, attempt_503,
                )
            if retry_on_503 > 0 and resp.status_code == 503:
                backoffs = (3, 6, 10)
                delay = backoffs[attempt_503] if attempt_503 < len(backoffs) else 10
                await asyncio.sleep(delay)
                return await invoke_gemini_generate(
                    api_key, settings["model"], prompt, max_output_tokens, temperature,
                    thinking_level, use_thinking_config, retry_on_503 - 1, retry_on_empty, attempt_503 + 1,
                )
            raise RuntimeError(scrub_secrets(ex_msg, (api_key,)))

        data = resp.json()
        text = extract_gemini_text(data)
        if not text:
            cands = data.get("candidates") or []
            finish = str((cands[0] or {}).get("finishReason") or "") if cands else ""
            if retry_on_empty > 0:
                await asyncio.sleep(3)
                return await invoke_gemini_generate(
                    api_key, settings["model"], prompt, max_output_tokens, temperature,
                    thinking_level, use_thinking_config, retry_on_503, retry_on_empty - 1, attempt_503,
                )
            raise RuntimeError(f"Resposta vazia/incompleta (finishReason={finish}) no modelo {settings['model']}.")

        um = data.get("usageMetadata")
        usage = None
        if isinstance(um, dict):
            usage = {
                "promptTokens": int(um.get("promptTokenCount") or 0),
                "outputTokens": int(um.get("candidatesTokenCount") or 0),
                "thoughtsTokens": int(um.get("thoughtsTokenCount") or 0),
                "totalTokens": int(um.get("totalTokenCount") or 0),
            }

        return {
            "text": text,
            "modelUsed": settings["model"],
            "thinkingLevel": settings["thinkingLevel"] if use_thinking_config else None,
            "latencyMs": elapsed_ms,
            "usage": usage,
        }
    except httpx.TimeoutException:
        # Cap timeout retries to at most 1 so we stay inside serverless duration limits
        if retry_on_503 > 0 and attempt_503 < 1:
            await asyncio.sleep(3)
            return await invoke_gemini_generate(
                api_key, settings["model"], prompt, max_output_tokens, temperature,
                thinking_level, use_thinking_config, 0, retry_on_empty, attempt_503 + 1,
            )
        raise RuntimeError(
            format_http_error_pt(exc_msg="timeout", timeout_sec=timeout_sec, model_name=settings["model"])
        )
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(
            scrub_secrets(
                format_http_error_pt(exc_msg=str(exc), timeout_sec=timeout_sec, model_name=settings["model"]),
                (api_key,),
            )
        )


async def _invoke_openai_compatible_llm(
    provider_label: str,
    endpoint: str,
    headers: dict[str, str],
    model: str,
    prompt: str,
    system_prompt: str,
    max_output_tokens: int = 700,
) -> dict[str, Any]:
    if not _SAFE_GENERIC_MODEL_RE.fullmatch(str(model or "")):
        raise RuntimeError("Nome de modelo inválido.")
    body = {
        "model": model,
        "temperature": 0.35,
        "max_tokens": max_output_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
    }
    raw_auth = str(headers.get("Authorization") or "").replace("Bearer ", "").strip()
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(endpoint, headers=headers, json=body)
        if resp.status_code >= 400:
            raise RuntimeError(
                scrub_secrets(
                    format_http_error_pt(status_code=resp.status_code, api_msg=resp.text[:250], timeout_sec=30, model_name=model),
                    (raw_auth,),
                )
            )
        data = resp.json()
        choices = data.get("choices") or []
        content = (((choices[0] or {}).get("message") or {}).get("content")) if choices else None
        if not content or not str(content).strip():
            raise RuntimeError(f"Resposta vazia do provedor {provider_label} ({model}).")
        return {
            "text": str(content).strip(),
            "modelUsed": model,
            "thinkingLevel": None,
            "latencyMs": int((time.perf_counter() - t0) * 1000),
            "usage": None,
            "fallbackUsed": False,
        }
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(
            scrub_secrets(format_http_error_pt(exc_msg=str(exc), timeout_sec=30, model_name=model), (raw_auth,))
        )


async def invoke_external_llm(
    config: dict[str, Any],
    prompt: str,
    max_output_tokens: int = 700,
) -> dict[str, Any] | None:
    provider = str(config.get("aiProvider") or "").strip().lower()
    api_key = str(config.get("apiKey") or "").strip()

    if provider == "gemini" and api_key:
        req_model = str(config.get("model") or "gemini-helium")
        req_think = str(config.get("thinkingLevel") or "")
        allow_fb = bool(config.get("allowFallback"))
        chain = get_gemini_fallback_chain(req_model, allow_fallback=allow_fb)
        last_err: str | None = None
        for idx, cand_model in enumerate(chain):
            try:
                cand_think = req_think if idx == 0 else ""
                res = await invoke_gemini_generate(
                    api_key=api_key,
                    model=cand_model,
                    prompt=prompt,
                    max_output_tokens=max_output_tokens,
                    thinking_level=cand_think,
                )
                return {**res, "fallbackUsed": idx > 0}
            except Exception as exc:
                last_err = str(exc)
                if "HTTP 401" in last_err or "HTTP 403" in last_err:
                    raise RuntimeError(last_err)
        raise RuntimeError(last_err or "Falha ao consultar API Gemini.")

    if provider == "groq" and api_key:
        model = str(config.get("model") or "llama-3.3-70b-versatile")
        return await _invoke_openai_compatible_llm(
            provider_label="Groq",
            endpoint="https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            model=model,
            prompt=prompt,
            system_prompt=(
                "Você é um analista CNPI sênior especializado em ações brasileiras da B3, "
                "valuation fundamentalista (Bazin, Graham, Peter Lynch, Barsi e Fluxo de Caixa Descontado). "
                "Responda sempre em português claro e objetivo."
            ),
            max_output_tokens=max_output_tokens,
        )

    if provider == "openrouter" and api_key:
        model = str(config.get("model") or "meta-llama/llama-3.3-70b-instruct:free")
        referer = os.getenv("APP_BASE_URL", "").strip() or "https://b3-ai-valuation.vercel.app"
        return await _invoke_openai_compatible_llm(
            provider_label="OpenRouter",
            endpoint="https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "HTTP-Referer": referer},
            model=model,
            prompt=prompt,
            system_prompt=(
                "Você é um analista CNPI sênior especializado em ações brasileiras da B3 e valuation fundamentalista. "
                "Responda em português."
            ),
            max_output_tokens=max_output_tokens,
        )

    if provider == "ollama":
        base = validate_ollama_url(str(config.get("ollamaUrl") or "http://localhost:11434"))
        model = str(config.get("model") or "llama3.1").strip()
        if not _SAFE_GENERIC_MODEL_RE.fullmatch(model):
            raise RuntimeError("Nome de modelo inválido.")
        body = {"model": model, "stream": False, "messages": [{"role": "user", "content": prompt}]}
        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=45.0, follow_redirects=False) as client:
                resp = await client.post(f"{base}/api/chat", json=body)
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            raise RuntimeError(scrub_secrets(f"Falha ao conectar ao Ollama local ({type(exc).__name__}).")) from exc
        return {
            "text": str(data["message"]["content"]),
            "modelUsed": model,
            "thinkingLevel": None,
            "latencyMs": int((time.perf_counter() - t0) * 1000),
            "usage": None,
            "fallbackUsed": False,
        }

    return None


async def run_llm_with_quota(
    config: dict[str, Any],
    prompt: str,
    root_dir: str | Path = "",
    max_output_tokens: int = 900,
    fallback_output_tokens: int = 250,
) -> tuple[dict[str, Any] | None, str | None]:
    provider_name = str(config.get("aiProvider") or "local").strip().lower()
    if provider_name in ("", "local"):
        return None, None
    if provider_name == "gemini" and root_dir:
        est_in = int(math.ceil(len(prompt) / 3.5))
        q_check = test_ai_quota_allowance(root_dir, config, estimated_input_tokens=est_in)
        if not q_check["allowed"]:
            return None, q_check["reason"]
    try:
        llm_res = await invoke_external_llm(config, prompt, max_output_tokens=max_output_tokens)
        if llm_res and str(llm_res.get("text") or "").strip():
            if provider_name == "gemini" and root_dir:
                usage = llm_res.get("usage") or {}
                in_tok = int(usage.get("promptTokens") or math.ceil(len(prompt) / 3.5))
                tot_tok = int(usage.get("totalTokens") or (in_tok + fallback_output_tokens))
                record_ai_quota_usage(root_dir, llm_res["modelUsed"], in_tok, tot_tok)
            return llm_res, None
        return None, None
    except Exception as exc:
        return None, str(exc)


def _ai_db_scope(root_dir: str | Path) -> str:
    p = Path(root_dir)
    if p.parent.name == "users" and p.name:
        cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", p.name)[:40]
        if cleaned:
            return cleaned
    return "default"


def get_ai_cache_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:24]


def read_ai_cache(root_dir: str | Path, cache_key: str, ttl_minutes: int = 360) -> dict[str, Any] | None:
    if not root_dir:
        return None
    path = Path(root_dir) / "data" / "ai_cache" / f"{cache_key}.json"
    if path.exists():
        try:
            age_min = (time.time() - path.stat().st_mtime) / 60.0
            if age_min <= ttl_minutes:
                cached = read_json_file(path)
                if isinstance(cached, dict):
                    return cached
        except Exception:
            pass
    if is_db_cache_enabled():
        db_key = f"ai_cache:{_ai_db_scope(root_dir)}:{cache_key}"
        db_cached = read_db_market_cache(
            root_dir,
            db_key,
            max_age_hours=max(float(ttl_minutes) / 60.0, 1.0 / 60.0),
            expected_type=dict,
        )
        if isinstance(db_cached, dict):
            try:
                ensure_directory(path.parent)
                write_json_file(path, db_cached)
            except Exception:
                pass
            return db_cached
    return None


def write_ai_cache(root_dir: str | Path, cache_key: str, data: dict[str, Any], ttl_minutes: int = 360) -> None:
    if not root_dir:
        return
    try:
        cache_dir = ensure_directory(Path(root_dir) / "data" / "ai_cache")
        write_json_file(cache_dir / f"{cache_key}.json", data)
    except Exception:
        pass
    if is_db_cache_enabled():
        db_key = f"ai_cache:{_ai_db_scope(root_dir)}:{cache_key}"
        write_db_market_cache(root_dir, db_key, data)
        delete_expired_db_caches(root_dir, "ai_cache:", max_age_hours=max(24.0, float(ttl_minutes) / 60.0))


def get_ai_quota_limits(config: dict[str, Any] | None) -> dict[str, int]:
    cfg = config or {}
    rpm = int(cfg.get("rpmLimit") or 5) if int(cfg.get("rpmLimit") or 0) > 0 else 5
    tpm = int(cfg.get("tpmLimit") or 250000) if int(cfg.get("tpmLimit") or 0) > 0 else 250000
    rpd = int(cfg.get("rpdLimit") or 20) if int(cfg.get("rpdLimit") or 0) > 0 else 20
    return {"rpm": rpm, "tpm": tpm, "rpd": rpd}


def _read_ai_quota_raw(root_dir: str | Path) -> dict[str, Any]:
    today = today_brt_iso()
    default_obj: dict[str, Any] = {"date": today, "dailyCount": 0, "recentCalls": []}
    if not root_dir:
        return default_obj
    q_path = Path(root_dir) / "data" / "ai_quota.json"
    raw: Any = None
    if is_db_cache_enabled():
        db_key = f"ai_quota:{_ai_db_scope(root_dir)}"
        db_raw = read_db_market_cache(root_dir, db_key, max_age_hours=26.0, expected_type=dict)
        if isinstance(db_raw, dict):
            raw = db_raw
            try:
                write_json_file(q_path, db_raw)
            except Exception:
                pass
    if raw is None:
        raw = read_json_file(q_path, default=default_obj)
    if not isinstance(raw, dict) or str(raw.get("date")) != today:
        return default_obj
    now_unix = int(time.time())
    kept = [c for c in (raw.get("recentCalls") or []) if int(c.get("ts") or 0) > (now_unix - 60)]
    return {"date": today, "dailyCount": int(raw.get("dailyCount") or 0), "recentCalls": kept}


def get_ai_quota_status(root_dir: str | Path = "", config: dict[str, Any] | None = None) -> dict[str, Any]:
    lim = get_ai_quota_limits(config)
    raw = _read_ai_quota_raw(root_dir)
    calls = raw["recentCalls"]
    rpm_used = len(calls)
    tpm_used = sum(int(c.get("inputTokens") or 0) for c in calls)
    oldest_ts = min((int(c.get("ts") or 0) for c in calls), default=None)
    next_slot = 0
    if rpm_used >= lim["rpm"] and oldest_ts is not None:
        next_slot = max(1, int(60 - (int(time.time()) - oldest_ts)))
    rpd_used = int(raw["dailyCount"])
    return {
        "date": raw["date"],
        "rpmUsed": rpm_used,
        "rpmLimit": lim["rpm"],
        "tpmUsed": tpm_used,
        "tpmLimit": lim["tpm"],
        "rpdUsed": rpd_used,
        "rpdLimit": lim["rpd"],
        "rpdRemaining": max(0, lim["rpd"] - rpd_used),
        "nextSlotSeconds": next_slot,
    }


def test_ai_quota_allowance(
    root_dir: str | Path = "",
    config: dict[str, Any] | None = None,
    estimated_input_tokens: int = 300,
) -> dict[str, Any]:
    st = get_ai_quota_status(root_dir=root_dir, config=config)
    if st["rpdUsed"] >= st["rpdLimit"]:
        return {
            "allowed": False,
            "reason": (
                f"Limite diário da chave gratuita atingido ({st['rpdUsed']}/{st['rpdLimit']} RPD). "
                "Usando Motor Quantitativo Local até amanhã ou zere o contador nas configurações."
            ),
            "status": st,
        }
    if st["rpmUsed"] >= st["rpmLimit"]:
        return {
            "allowed": False,
            "reason": (
                f"Proteção RPM ativa ({st['rpmUsed']}/{st['rpmLimit']} req/min). "
                f"Aguarde {st['nextSlotSeconds']}s antes da próxima chamada para evitar erro 429."
            ),
            "status": st,
        }
    if (st["tpmUsed"] + estimated_input_tokens) > st["tpmLimit"]:
        return {
            "allowed": False,
            "reason": (
                f"Proteção TPM ativa ({st['tpmUsed']}/{st['tpmLimit']} tokens/min). "
                "Aguarde alguns segundos antes da próxima chamada."
            ),
            "status": st,
        }
    return {"allowed": True, "reason": None, "status": st}


def record_ai_quota_usage(
    root_dir: str | Path,
    model: str = "",
    input_tokens: int = 0,
    total_tokens: int = 0,
) -> None:
    if not root_dir:
        return
    raw = _read_ai_quota_raw(root_dir)
    calls = list(raw["recentCalls"])
    calls.append(
        {
            "ts": int(time.time()),
            "inputTokens": max(1, int(input_tokens)),
            "totalTokens": max(1, int(total_tokens)),
            "model": model,
        }
    )
    updated = {"date": raw["date"], "dailyCount": int(raw["dailyCount"]) + 1, "recentCalls": calls}
    write_json_file(Path(root_dir) / "data" / "ai_quota.json", updated)
    if is_db_cache_enabled():
        write_db_market_cache(root_dir, f"ai_quota:{_ai_db_scope(root_dir)}", updated)


def reset_ai_quota(root_dir: str | Path) -> dict[str, Any]:
    today = today_brt_iso()
    empty: dict[str, Any] = {"date": today, "dailyCount": 0, "recentCalls": []}
    if root_dir:
        write_json_file(Path(root_dir) / "data" / "ai_quota.json", empty)
        if is_db_cache_enabled():
            write_db_market_cache(root_dir, f"ai_quota:{_ai_db_scope(root_dir)}", empty)
    return empty


async def test_ai_connection(config: dict[str, Any], root_dir: str | Path = "") -> dict[str, Any]:
    provider = str(config.get("aiProvider") or "").strip().lower()
    if provider in ("", "local"):
        return {
            "ok": True,
            "provider": "local",
            "modelUsed": "Motor Quantitativo Local",
            "thinkingLevel": None,
            "latencyMs": 0,
            "usage": None,
            "fallbackUsed": False,
            "quota": get_ai_quota_status(root_dir=root_dir, config=config),
            "error": None,
        }
    if provider == "gemini" and root_dir:
        check = test_ai_quota_allowance(root_dir=root_dir, config=config, estimated_input_tokens=20)
        if not check["allowed"]:
            return {
                "ok": False,
                "provider": provider,
                "modelUsed": None,
                "thinkingLevel": None,
                "latencyMs": 0,
                "usage": None,
                "fallbackUsed": False,
                "quota": check["status"],
                "error": check["reason"],
            }
    try:
        res = await invoke_external_llm(config, "Responda apenas: OK", max_output_tokens=64)
        if not res or not str(res.get("text") or "").strip():
            return {
                "ok": False,
                "provider": provider,
                "modelUsed": None,
                "thinkingLevel": None,
                "latencyMs": 0,
                "usage": None,
                "fallbackUsed": False,
                "quota": get_ai_quota_status(root_dir=root_dir, config=config),
                "error": "Verifique se a chave de API está preenchida corretamente.",
            }
        if provider == "gemini" and root_dir:
            usage = res.get("usage") or {}
            in_tok = int(usage.get("promptTokens") or 10)
            tot_tok = int(usage.get("totalTokens") or 20)
            record_ai_quota_usage(root_dir, model=res["modelUsed"], input_tokens=in_tok, total_tokens=tot_tok)
        return {
            "ok": True,
            "provider": provider,
            "modelUsed": res["modelUsed"],
            "thinkingLevel": res.get("thinkingLevel"),
            "latencyMs": res["latencyMs"],
            "usage": res.get("usage"),
            "fallbackUsed": res.get("fallbackUsed", False),
            "quota": get_ai_quota_status(root_dir=root_dir, config=config),
            "error": None,
        }
    except Exception as exc:
        api_key = str(config.get("apiKey") or "")
        return {
            "ok": False,
            "provider": provider,
            "modelUsed": None,
            "thinkingLevel": None,
            "latencyMs": 0,
            "usage": None,
            "fallbackUsed": False,
            "quota": get_ai_quota_status(root_dir=root_dir, config=config),
            "error": scrub_secrets(str(exc), (api_key,)),
        }


async def invoke_ai_analysis(
    payload: dict[str, Any],
    config: dict[str, Any],
    root_dir: str | Path = "",
    intel_root_dir: str | Path | None = None,
) -> dict[str, Any]:
    shared_intel_root = intel_root_dir if intel_root_dir is not None else root_dir
    mode = str(payload.get("mode") or "stock")
    selic = float(parse_pt_number(payload.get("selic")) or 13.75)
    force_refresh = payload.get("forceRefresh") is True
    provider_name = str(config.get("aiProvider") or "local").strip().lower()
    cfg_model = str(config.get("model") or "")
    cfg_think = str(config.get("thinkingLevel") or "").strip().upper()

    override_model = str(payload.get("overrideModel") or "").strip()
    effective_cfg = dict(config)
    if override_model:
        if not _SAFE_GENERIC_MODEL_RE.fullmatch(override_model):
            raise ValueError("Modelo alternativo inválido.")
        cfg_model = override_model
        cfg_think = ""
        effective_cfg.update(
            {
                "aiProvider": provider_name,
                "model": override_model,
                "thinkingLevel": "",
                "allowFallback": False,
            }
        )
    cache_ttl = int(effective_cfg.get("aiCacheMinutes") or 360)
    if cache_ttl <= 0:
        cache_ttl = 360

    if payload.get("useWebIntel") is not None:
        use_web_intel = bool(payload["useWebIntel"])
    elif effective_cfg.get("useWebIntel") is not None:
        use_web_intel = bool(effective_cfg["useWebIntel"])
    else:
        use_web_intel = True

    if mode == "ranking":
        items = list((payload.get("stocks") or [])[:15])
        if not items:
            return {
                "mode": "ranking",
                "llmUsed": False,
                "provider": "Motor Quantitativo Local",
                "modelUsed": "Quantitativo Local",
                "thinkingLevel": None,
                "latencyMs": 0,
                "usage": None,
                "fromCache": False,
                "fallbackUsed": False,
                "webIntelUsed": False,
                "webIntelStats": None,
                "quota": get_ai_quota_status(root_dir=root_dir, config=effective_cfg),
                "llmError": None,
                "markdown": "### Nenhuma ação selecionada\n\nSelecione ao menos uma ação na tabela para gerar a análise.",
                "analyzedAt": fmt_brt_datetime(),
            }
        source_label = str(payload.get("sourceLabel") or "").strip()
        report_title = (
            f"### Síntese Quantitativa — {source_label} ({len(items)} ações)"
            if source_label
            else f"### Síntese Quantitativa do Ranking ({len(items)} ações)"
        )
        summaries: list[str] = []
        compact_rows: list[str] = []
        for it in items:
            vals = it.get("valuations") or {}
            q = get_quant_ai_assessment(it, selic=selic, valuations=vals)
            dl_txt = format_pt_num(it.get("dlEbitda")) if it.get("dlEbitda") is not None else "N/A"
            ml_txt = f"{format_pt_num(it.get('margemLiquida'))}%" if it.get("margemLiquida") is not None else "-"
            bazin_txt = f"R$ {format_pt_num(vals.get('bazinPrice'))}" if vals.get("bazinPrice") is not None else "N/A"
            graham_txt = f"R$ {format_pt_num(vals.get('grahamPrice'))}" if vals.get("grahamPrice") is not None else "N/A"
            lynch_txt = format_pt_num(vals.get("lynchRatio")) if vals.get("lynchRatio") is not None else "N/A"
            dcf_txt = f"R$ {format_pt_num(vals.get('dcfPrice'))}" if vals.get("dcfPrice") is not None else "N/A"
            summaries.append(
                f"- {it.get('ticker')} ({it.get('segmentoLabel')}): Cotação R$ {format_pt_num(it.get('price'))} | "
                f"DY {format_pt_num(it.get('dy'))}% | P/L {format_pt_num(it.get('pl'))} | Marg. Líq. {ml_txt} | "
                f"ROE {format_pt_num(it.get('roe'))}% | DL/EBITDA {dl_txt} | Bazin {bazin_txt} | Graham {graham_txt} | "
                f"Lynch {lynch_txt} | DCF {dcf_txt} | Score IA {q['score']}/100"
            )
            compact_rows.append(
                f"{it.get('ticker')}|{it.get('segmentoLabel')}|{format_pt_num(it.get('price'))}|"
                f"{format_pt_num(it.get('dy'))}%|{format_pt_num(it.get('pl'))}|{format_pt_num(it.get('roe'))}%|"
                f"{dl_txt}|{format_pt_num(vals.get('bazinPrice'))}|{format_pt_num(vals.get('grahamPrice'))}|"
                f"{lynch_txt}|{format_pt_num(vals.get('dcfPrice'))}|{q['score']}"
            )

        local_report = "\n".join(
            [
                report_title,
                "",
                f"Selic atual considerada: **{format_pt_num(selic)}% a.a.**",
                "",
                "\n".join(summaries),
                "",
                "**Leitura do Motor Quantitativo:**",
                "- Priorize papéis com convergência positiva em pelo menos 3 dos 4 métodos (Bazin, Graham, DCF e Peter Lynch >= 1,50).",
                "- Observe a diversificação setorial (evite concentrar apenas em Seguros ou Energia se busca equilíbrio de fluxo de caixa).",
                "- Configure opcionalmente uma chave gratuita (Google Gemini, Groq ou OpenRouter) em **Automação & IA** para gerar comentários qualitativos aprofundados via LLM.",
            ]
        )

        cache_key = get_ai_cache_key(
            f"ranking|{provider_name}|{cfg_model}|{cfg_think}|webIntel={use_web_intel}|{source_label}|{format_pt_num(selic)}|"
            + ";".join(compact_rows)
        )
        if provider_name != "local" and not force_refresh and root_dir:
            cached = read_ai_cache(root_dir, cache_key, ttl_minutes=cache_ttl)
            if cached:
                return {
                    "mode": "ranking",
                    "llmUsed": bool(cached.get("llmUsed")),
                    "provider": str(cached.get("provider") or ""),
                    "modelUsed": str(cached.get("modelUsed") or ""),
                    "thinkingLevel": cached.get("thinkingLevel"),
                    "latencyMs": 0,
                    "usage": None,
                    "fromCache": True,
                    "fallbackUsed": False,
                    "webIntelUsed": bool(cached.get("webIntelUsed")),
                    "webIntelStats": cached.get("webIntelStats"),
                    "quota": get_ai_quota_status(root_dir=root_dir, config=effective_cfg),
                    "llmError": None,
                    "markdown": str(cached.get("markdown") or ""),
                    "analyzedAt": str(cached.get("analyzedAt") or ""),
                }

        web_intel_used = False
        web_intel_stats = None
        intel_block = ""
        if provider_name != "local" and use_web_intel and shared_intel_root:
            intel_list = await get_batch_ranking_intel(shared_intel_root, items, news_limit=3, cvm_limit=3)
            intel_lines: list[str] = []
            cvm_total = 0
            news_total = 0
            src_set: set[str] = set()
            for st_intel in intel_list:
                c_cnt = len(st_intel.get("cvmFilings") or [])
                n_cnt = len(st_intel.get("news") or [])
                cvm_total += c_cnt
                news_total += n_cnt
                if c_cnt > 0:
                    src_set.add("CVM")
                if n_cnt > 0:
                    src_set.add("Google News")
                line = format_public_intel_for_prompt(st_intel, compact=True)
                if line:
                    intel_lines.append(f"- {line}")
            if intel_lines:
                web_intel_used = True
                intel_block = (
                    "\nCONTEXTO RECENTE DE FONTES PÚBLICAS GRATUITAS (CVM + Google News):\n"
                    + "\n".join(intel_lines)
                    + "\n"
                )
            web_intel_stats = {
                "tickersEnriched": len(intel_lines),
                "cvmTotal": cvm_total,
                "newsTotal": news_total,
                "sourcesUsed": sorted(src_set),
            }

        llm_res = None
        llm_used = False
        llm_error = None
        if provider_name != "local":
            origin_hint = f" (origem: {source_label})" if source_label else ""
            if web_intel_used:
                prompt = (
                    f"Analista CNPI B3 (Selic {format_pt_num(selic)}%): avalie as {len(items)} ações abaixo{origin_hint} "
                    "cruzando os múltiplos com o contexto recente de CVM e notícias.\n"
                    "Ticker|Setor|R$|DY|PL|ROE|DL/EBITDA|Bazin|Graham|Lynch|DCF|Score\n"
                    + "\n".join(compact_rows)
                    + f"\n{intel_block}\n"
                    "Responda em português objetivo (máximo 400 palavras):\n"
                    "1. Ranking Final Recomendado (Top 5 para investir agora), cruzando margem de segurança, qualidade e os fatos/notícias recentes;\n"
                    "2. Riscos setoriais, notícias negativas ou possíveis value traps identificados;\n"
                    "3. O que monitorar nos próximos balanços e proventos."
                )
            else:
                prompt = (
                    f"Analista CNPI B3 (Selic {format_pt_num(selic)}%): avalie as {len(items)} ações abaixo{origin_hint}.\n"
                    "Ticker|Setor|R$|DY|PL|ROE|DL/EBITDA|Bazin|Graham|Lynch|DCF|Score\n"
                    + "\n".join(compact_rows)
                    + "\n\nResponda em português objetivo (máximo 280 palavras):\n"
                    "1. Top 3 destaques por margem de segurança combinada e qualidade;\n"
                    "2. Riscos setoriais ou possíveis value traps na lista;\n"
                    "3. O que acompanhar nos próximos resultados trimestrais."
                )

            llm_res, llm_error = await run_llm_with_quota(
                effective_cfg, prompt, root_dir=root_dir, max_output_tokens=950, fallback_output_tokens=300
            )
            llm_used = llm_res is not None

        out_obj = {
            "mode": "ranking",
            "llmUsed": llm_used,
            "provider": provider_name if llm_used else "Motor Quantitativo Local",
            "modelUsed": str(llm_res["modelUsed"]) if llm_used else "Quantitativo Local",
            "thinkingLevel": llm_res.get("thinkingLevel") if llm_used else None,
            "latencyMs": int(llm_res["latencyMs"]) if llm_used else 0,
            "usage": llm_res.get("usage") if llm_used else None,
            "fromCache": False,
            "fallbackUsed": bool(llm_res.get("fallbackUsed")) if llm_used else False,
            "webIntelUsed": web_intel_used,
            "webIntelStats": web_intel_stats,
            "quota": get_ai_quota_status(root_dir=root_dir, config=effective_cfg),
            "llmError": llm_error,
            "markdown": str(llm_res["text"]) if llm_used else local_report,
            "analyzedAt": fmt_brt_datetime(),
        }
        if llm_used and root_dir:
            write_ai_cache(root_dir, cache_key, out_obj, ttl_minutes=cache_ttl)
        return out_obj

    # Modo single stock
    stock = payload.get("stock") or {}
    vals = payload.get("valuations") or {}
    quant = get_quant_ai_assessment(stock, selic=selic, valuations=vals)

    local_lines = [
        f"### Diagnóstico Quantitativo — {stock.get('ticker')} ({stock.get('companyName')})",
        f"**Parecer:** {quant['verdict']} | **Score IA:** {quant['score']}/100 | **Consenso Positivo:** {quant['consensusCount']}/4 métodos",
        "",
    ]
    if quant["strengths"]:
        local_lines.append("**Pontos Fortes:**")
        local_lines.extend(f"- {s}" for s in quant["strengths"])
        local_lines.append("")
    if quant["risks"]:
        local_lines.append("**Pontos de Atenção / Riscos:**")
        local_lines.extend(f"- {r}" for r in quant["risks"])
        local_lines.append("")
    local_lines.extend(
        [
            f"**Premissas DCF sugeridas (Selic {format_pt_num(selic)}% + Prêmio Setorial):**",
            f"- Taxa de crescimento esperada (5A): **{format_pt_num(quant['suggestedGrowth'])}% a.a.**",
            f"- Taxa de desconto (Ke/WACC): **{format_pt_num(quant['suggestedDiscount'])}% a.a.**",
            f"- Crescimento perpétuo: **{format_pt_num(quant['suggestedPerp'])}% a.a.**",
        ]
    )

    sig = (
        f"{stock.get('ticker')}|{provider_name}|{cfg_model}|{cfg_think}|webIntel={use_web_intel}|"
        f"{format_pt_num(selic)}|{format_pt_num(stock.get('price'))}|"
        f"{format_pt_num(vals.get('bazinPrice'))}|{format_pt_num(vals.get('grahamPrice'))}|"
        f"{format_pt_num(vals.get('lynchRatio'))}|{format_pt_num(vals.get('dcfPrice'))}"
    )
    cache_key = get_ai_cache_key(f"stock|{sig}")
    if provider_name != "local" and not force_refresh and root_dir:
        cached = read_ai_cache(root_dir, cache_key, ttl_minutes=cache_ttl)
        if cached:
            return {
                "mode": "stock",
                "ticker": str(stock.get("ticker") or ""),
                "quant": quant,
                "llmUsed": bool(cached.get("llmUsed")),
                "provider": str(cached.get("provider") or ""),
                "modelUsed": str(cached.get("modelUsed") or ""),
                "thinkingLevel": cached.get("thinkingLevel"),
                "latencyMs": 0,
                "usage": None,
                "fromCache": True,
                "fallbackUsed": False,
                "webIntelUsed": bool(cached.get("webIntelUsed")),
                "webIntelStats": cached.get("webIntelStats"),
                "quota": get_ai_quota_status(root_dir=root_dir, config=effective_cfg),
                "llmError": None,
                "markdown": str(cached.get("markdown") or ""),
                "analyzedAt": str(cached.get("analyzedAt") or ""),
            }

    web_intel_used = False
    web_intel_stats = None
    intel_block = ""
    if provider_name != "local" and use_web_intel and shared_intel_root and str(stock.get("ticker") or "").strip():
        st_intel = None
        try:
            st_intel = await get_stock_public_intel(
                root_dir=shared_intel_root,
                ticker=str(stock.get("ticker") or ""),
                company_name=str(stock.get("companyName") or ""),
                include_proventos=True,
                news_limit=6,
                cvm_limit=6,
            )
        except ValueError:
            st_intel = None
        if st_intel:
            intel_block = format_public_intel_for_prompt(st_intel, compact=False)
            if intel_block.strip():
                web_intel_used = True
            fin = st_intel.get("financials") or {}
            web_intel_stats = {
                "newsCount": len(st_intel.get("news") or []),
                "cvmCount": len(st_intel.get("cvmFilings") or []),
                "proventosCount": len(st_intel.get("proventos") or []),
                "ultimoBalanco": str(fin.get("ultimoBalanco") or ""),
                "sourcesUsed": list(st_intel.get("sourcesUsed") or []),
            }

    llm_res = None
    llm_used = False
    llm_error = None
    if provider_name != "local":
        indicators_line = (
            f"Indicadores (Selic {format_pt_num(selic)}%): Preço R$ {format_pt_num(stock.get('price'))} | "
            f"DY {format_pt_num(stock.get('dy'))}% | P/L {format_pt_num(stock.get('pl'))} | "
            f"P/VP {format_pt_num(stock.get('pvp'))} | Marg. Líq. {format_pt_num(stock.get('margemLiquida'))}% | "
            f"ROE {format_pt_num(stock.get('roe'))}% | DL/EBITDA {format_pt_num(stock.get('dlEbitda'))} | "
            f"LPA {format_pt_num(stock.get('lpa'))} | VPA {format_pt_num(stock.get('vpa'))} | "
            f"CAGR Receita 5A {format_pt_num(stock.get('receitasCagr5'))}%."
        )
        vals_line = (
            f"Valuations: Bazin R$ {format_pt_num(vals.get('bazinPrice'))} ({format_pt_num(vals.get('bazinMargin'))}%) | "
            f"Graham R$ {format_pt_num(vals.get('grahamPrice'))} ({format_pt_num(vals.get('grahamMargin'))}%) | "
            f"Lynch {format_pt_num(vals.get('lynchRatio'))} | "
            f"DCF R$ {format_pt_num(vals.get('dcfPrice'))} ({format_pt_num(vals.get('dcfUpside'))}%)."
        )
        if web_intel_used:
            prompt = (
                f"Analista CNPI B3: analise {stock.get('ticker')} ({stock.get('companyName')}, "
                f"{stock.get('segmentoLabel')}) combinando indicadores fundamentalistas e fontes públicas recentes.\n"
                f"{indicators_line}\n{vals_line}\n\n"
                f"FONTES PÚBLICAS GRATUITAS COLETADAS:\n{intel_block}\n\n"
                "Responda em português objetivo (máximo 340 palavras):\n"
                "1. Tese e veredito atual cruzando os 4 métodos de valuation com o último balanço 3M/12M;\n"
                "2. Leitura dos fatos relevantes (CVM), proventos recentes e notícias (catalisadores e riscos / value trap);\n"
                f"3. Avaliação das premissas DCF (cresc. {format_pt_num(quant['suggestedGrowth'])}%, "
                f"desc. {format_pt_num(quant['suggestedDiscount'])}%) e o que monitorar no próximo resultado trimestral."
            )
        else:
            prompt = (
                f"Analista CNPI B3: analise {stock.get('ticker')} ({stock.get('companyName')}, "
                f"{stock.get('segmentoLabel')}).\n"
                f"{indicators_line}\n{vals_line}\n\n"
                "Responda em português objetivo (máximo 240 palavras):\n"
                "1. Tese e leitura do preço frente aos 4 métodos;\n"
                "2. Pontos fortes e riscos (value trap/dívida);\n"
                f"3. O que monitorar nos balanços e avaliação das premissas DCF "
                f"(cresc. {format_pt_num(quant['suggestedGrowth'])}%, desc. {format_pt_num(quant['suggestedDiscount'])}%)."
            )

        llm_res, llm_error = await run_llm_with_quota(
            effective_cfg, prompt, root_dir=root_dir, max_output_tokens=900, fallback_output_tokens=250
        )
        llm_used = llm_res is not None

    out_obj = {
        "mode": "stock",
        "ticker": str(stock.get("ticker") or ""),
        "quant": quant,
        "llmUsed": llm_used,
        "provider": provider_name if llm_used else "Motor Quantitativo Local",
        "modelUsed": str(llm_res["modelUsed"]) if llm_used else "Quantitativo Local",
        "thinkingLevel": llm_res.get("thinkingLevel") if llm_used else None,
        "latencyMs": int(llm_res["latencyMs"]) if llm_used else 0,
        "usage": llm_res.get("usage") if llm_used else None,
        "fromCache": False,
        "fallbackUsed": bool(llm_res.get("fallbackUsed")) if llm_used else False,
        "webIntelUsed": web_intel_used,
        "webIntelStats": web_intel_stats,
        "quota": get_ai_quota_status(root_dir=root_dir, config=effective_cfg),
        "llmError": llm_error,
        "markdown": str(llm_res["text"]) if llm_used else "\n".join(local_lines),
        "analyzedAt": fmt_brt_datetime(),
    }
    if llm_used and root_dir:
        write_ai_cache(root_dir, cache_key, out_obj, ttl_minutes=cache_ttl)
    return out_obj


async def send_webhook_alert(webhook_url: str, message: str) -> dict[str, Any]:
    raw_url = str(webhook_url or "").strip()
    if not raw_url:
        return {"sent": False, "reason": "Webhook URL não configurada."}
    try:
        safe_url = validate_webhook_url(raw_url)
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            resp = await client.post(safe_url, json={"content": message, "text": message})
            resp.raise_for_status()
        return {"sent": True}
    except Exception as exc:
        return {"sent": False, "reason": scrub_secrets(str(exc))}
