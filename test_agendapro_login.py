"""Diagnostico de AgendaPro: solo login y consultas GET, sin acceso a Supabase.

Reemplaza UNICAMENTE test_agendapro_login.py y ejecuta el workflow existente
"Test AgendaPro Login". No reemplaza sync_niki_agendapro_multilocal.py.
No imprime credenciales, cookies, cabeceras de autenticacion ni datos de ventas.
"""

import json
import os
import re
import time
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests
from playwright.sync_api import sync_playwright


LOGIN_URL = "https://app.agendapro.com/sign_in"
ARG_TZ = ZoneInfo("America/Argentina/Buenos_Aires")
LOCATIONS = (
    311450, 441684, 438946, 433116, 297091, 433118, 355874, 182223,
    352403, 352405, 42969, 25626, 80886, 106380, 297090, 531550,
)
COOKIE_NAMES = {
    "ap_cognito_authorization", "_agendapro_session",
    "cognito_refresh_token", "cognito_last_auth",
}
BASE_HEADERS = {"Accept": "application/json", "User-Agent": "Mozilla/5.0"}


def emit(value):
    print(json.dumps(value, ensure_ascii=False, sort_keys=True), flush=True)


def safe_location(url):
    """Nunca devolver parametros de URL, que pueden contener datos sensibles."""
    parsed = urlsplit(url)
    return {"host": parsed.hostname, "ruta": parsed.path}


def response_summary(status, headers, url, body):
    lowered = {k.lower(): v for k, v in headers.items()}
    # Valores de cabeceras y cuerpos no se vuelcan al log, ni siquiera al fallar.
    return {
        "http": int(status),
        "destino": safe_location(url),
        "bytes_respuesta": len(body),
        "es_json": "json" in lowered.get("content-type", "").lower(),
        "pide_autenticacion": "www-authenticate" in lowered,
        "challenge_explicito": lowered.get("cf-mitigated", "").lower() == "challenge",
        "cabeceras_diagnostico_presentes": sorted(
            name for name in (
                "cf-ray", "cf-mitigated", "www-authenticate",
                "x-amzn-errortype", "retry-after", "x-cache",
            ) if name in lowered
        ),
    }


def requests_probe(session, url, headers=None):
    # No seguir redirecciones: no enviar un Cookie manual a otro destino.
    with session.get(url, headers=headers, timeout=45, allow_redirects=False) as res:
        return response_summary(res.status_code, res.headers, res.url, res.content)


def playwright_probe(context, url):
    response = context.request.get(
        url, headers={"Accept": "application/json"}, timeout=45000,
        max_redirects=0, fail_on_status_code=False,
    )
    try:
        return response_summary(
            response.status, response.headers, response.url, response.body(),
        )
    finally:
        response.dispose()


def scoped_cookies(session, cookies):
    """Mantener dominio/ruta/expiracion, sin crear Cookie global para otros hosts."""
    for cookie in cookies:
        if not re.fullmatch(r"\.?([a-z0-9-]+\.)*agendapro\.com", cookie["domain"]):
            continue
        expires = cookie.get("expires", -1)
        session.cookies.set(
            cookie["name"], cookie["value"], domain=cookie["domain"],
            path=cookie.get("path", "/"), secure=cookie.get("secure", True),
            expires=int(expires) if expires > 0 else None,
        )


def endpoints(day):
    iso, dmy = day.isoformat(), day.strftime("%d-%m-%Y")
    sales = (
        "https://agendapro.com/api/views/admin/v2/sales/sale"
        f"?per_page=100&page=1&end_date={iso}T23:59:59-03:00"
        f"&start_date={iso}T00:00:00-03:00"
    )
    return [
        ("pagos_control", (
            "https://agendapro.com/api/views/admin/v1/payments"
            f"?from={dmy}&to={dmy}&per_page=1"
            "&location_ids=" + ",".join(map(str, LOCATIONS)) + "&page=1"
        )),
        ("ventas_todos_los_locales", sales + "&" + "&".join(
            f"location_id[]={loc}" for loc in LOCATIONS
        )),
        ("ventas_solo_saavedra", sales + "&location_id[]=352403"),
    ]


def observations(results):
    by_key = {(r["prueba"], r["consulta"]): r.get("http") for r in results}
    old = by_key.get(("igual_al_importador", "ventas_todos_los_locales"))
    full = by_key.get(("cookies_completas", "ventas_todos_los_locales"))
    browser = by_key.get(("sesion_playwright", "ventas_todos_los_locales"))
    notes = []
    if old == 200:
        notes.append("La consulta original de ventas responde 200 en esta prueba.")
    elif full == 200:
        notes.append("Con las cookies completas responde 200; comparar manejo de sesion.")
    elif browser == 200:
        notes.append("Con la sesion de Playwright responde 200; comparar transporte y sesion.")
    for method in ("igual_al_importador", "cookies_completas", "sesion_playwright"):
        if (by_key.get((method, "ventas_todos_los_locales")) == 403
                and by_key.get((method, "ventas_solo_saavedra")) == 200):
            notes.append(
                f"{method}: Saavedra responde 200 y el filtro multilocal 403; "
                "revisar el alcance por local y el filtro antes de modificar autenticacion."
            )
    if not notes:
        notes.append("No se identifico una alternativa exitosa; el motivo del rechazo sigue pendiente.")
    return notes


def main():
    user = os.environ.get("AGENDAPRO_USER", "")
    password = os.environ.get("AGENDAPRO_PASSWORD", "")
    if not user or not password:
        emit({"diagnostico": "Faltan las variables de acceso usadas por el workflow."})
        return 1
    day = datetime.now(ARG_TZ).date()
    emit({"diagnostico": "AgendaPro solo lectura v1", "fecha_argentina": day.isoformat()})
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        try:
            context = browser.new_context()
            page = context.new_page()
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
            page.get_by_placeholder("user@example.com").fill(user)
            page.get_by_placeholder("Enter your password").fill(password)
            page.get_by_role("button", name="Log in").click()
            deadline = time.monotonic() + 60
            selected = {}
            while time.monotonic() < deadline:
                selected = {
                    c["name"]: c["value"] for c in context.cookies()
                    if c["name"] in COOKIE_NAMES
                }
                if "ap_cognito_authorization" in selected:
                    break
                page.wait_for_timeout(500)
            if "ap_cognito_authorization" not in selected:
                emit({"login": "No se obtuvo la cookie de autenticacion."})
                return 1
            # Conservar la muestra que el importador tomaria al detectar la cookie.
            cookie_header = "; ".join(f"{key}={value}" for key, value in selected.items())
            page.wait_for_url(
                lambda url: urlsplit(str(url)).path != "/sign_in", timeout=30000,
            )
            page.wait_for_timeout(2000)
            cookies = context.cookies()
            emit({"login": "completado", "pagina": safe_location(page.url),
                  "cookies_clave_presentes": sorted(selected),
                  "cantidad_cookies_totales": len(cookies)})
            with requests.Session() as original, requests.Session() as complete:
                scoped_cookies(complete, cookies)
                probes = [
                    ("igual_al_importador", lambda url: requests_probe(
                        original, url, {**BASE_HEADERS, "Cookie": cookie_header},
                    )),
                    ("cookies_completas", lambda url: requests_probe(
                        complete, url, BASE_HEADERS,
                    )),
                    ("sesion_playwright", lambda url: playwright_probe(context, url)),
                ]
                for name, probe in probes:
                    for label, url in endpoints(day):
                        try:
                            row = {"prueba": name, "consulta": label, **probe(url)}
                        except Exception as exc:
                            # Los mensajes de excepcion pueden contener URL o datos de sesion.
                            row = {"prueba": name, "consulta": label,
                                   "error_tipo": type(exc).__name__}
                        results.append(row)
                        emit(row)
            emit({"diagnostico_completado": True, "observaciones": observations(results),
                  "ventas_importadas": False, "supabase_consultado": False})
            return 0
        finally:
            browser.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        emit({"diagnostico_completado": False, "error_tipo": type(error).__name__,
              "detalle": "Fallo de preparacion/login; no se registran secretos ni datos personales."})
        raise SystemExit(1)
