import json
import os
import requests
from datetime import datetime, date

# --- KONFIGURASJON FOR SPRØYTEVARSLING UPPHEIM ---
NTFY_TOPIC = "Sproytevarsel_Uppheim5630"
TEST_MODUS = False

VIPS_URL = (
    "https://www.vips-landbruk.no/vipslogicproxy/rest/"
    "vipsmobile/presentasjoner?locale=nb&varselIder=5227"
)

# Eksakte koordinater for Uppheim (Haukåsvegen 13, Strandebarm)
LAT = 60.2757
LON = 5.9985
DEFAULT_HOYDE_MOH = 34

MAX_VIND = 3.0
MIN_NEDBOR = 0.5
MIN_TEMP_SKURV = 6.5
# ------------------------------------------------


def last_observasjoner():
    if os.path.exists("observasjoner.json"):
        with open("observasjoner.json", "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "gaard": "Uppheim",
        "hoyde_moh": DEFAULT_HOYDE_MOH,
        "siste_sproyting_dato": "2027-04-01",
        "sproytemiddel_type": "kontakt",
        "feromonfelle_snitt_per_uke": 0,
        "rognebaer_setting": "ukjent"
    }


def hent_vips():
    try:
        r = requests.get(VIPS_URL, timeout=15)
        r.raise_for_status()
        data = r.json()
        if not data:
            return "OK (utenfor sesong 1. apr - 15. okt)"
        return str(data[0])[:100]
    except Exception as e:
        return f"Feil mot VIPS: {e}"


def hent_met(lat, lon, alt):
    url = (
        f"https://api.met.no/weatherapi/locationforecast/"
        f"2.0/compact?lat={lat}&lon={lon}&altitude={alt}"
    )
    headers = {"User-Agent": "SproytevarslingUppheim/1.0"}
    r = requests.get(url, headers=headers, timeout=15)
    r.raise_for_status()
    return r.json()["properties"]["timeseries"]


def vurder_beskyttelse(obs):
    try:
        sist = date.fromisoformat(obs["siste_sproyting_dato"])
        dager = (date.today() - sist).days
        maks = 10 if obs.get("sproytemiddel_type") == "systemisk" else 7
        if 0 <= dager < maks:
            return True, f"Beskyttet ({dager}/{maks} dager brukt)"
        return False, f"Utlopt ({dager} dager siden sproyting)"
    except Exception:
        return False, "Ingen sproytedato registrert"


def analyser_skurv(ts):
    vate = 0
    temp_sum = 0.0
    regn_start = None
    vinduer = []

    for entry in ts[:48]:
        tid_iso = entry["time"].replace("Z", "+00:00")
        tid = datetime.fromisoformat(tid_iso).astimezone()
        det = entry["data"]["instant"]["details"]
        temp = det.get("air_temperature", 0)
        vind = det.get("wind_speed", 0)
        fukt = det.get("relative_humidity", 0)

        nedbor = 0.0
        if "next_1_hours" in entry["data"]:
            n1 = entry["data"]["next_1_hours"]["details"]
            nedbor = n1.get("precipitation_amount", 0.0)

        if nedbor >= MIN_NEDBOR and regn_start is None:
            regn_start = tid

        if nedbor >= MIN_NEDBOR or fukt >= 92:
            vate += 1
            temp_sum += temp
        elif vate < 6:
            vate = 0
            temp_sum = 0.0

        ok_tid = 6 <= tid.hour <= 22
        if regn_start is None and nedbor == 0 and vind <= MAX_VIND and temp >= 6 and ok_tid:
            vinduer.append(f"{tid.strftime('%a %H:%M')} ({vind} m/s, {temp}C)")

    risiko = "LAV"
    if vate >= 6:
        snitt = temp_sum / vate
        if snitt >= MIN_TEMP_SKURV:
            if (snitt >= 15 and vate >= 9) or (snitt >= 10 and vate >= 13) or (snitt >= 7 and vate >= 18):
                risiko = f"HOY ({vate}t fukt, snitt {snitt:.1f}C)"
            elif vate >= 8:
                risiko = f"MODERAT ({vate}t fukt, snitt {snitt:.1f}C)"

    return risiko, regn_start, vinduer


def vurder_moll(obs):
    feller = obs.get("feromonfelle_snitt_per_uke", 0)
    rogn = obs.get("rognebaer_setting", "ukjent")
    if feller == 0 and rogn == "ukjent":
        return "Ikke aktivert enna"
    info = f"Feller: {feller}/uke | Rogn: {rogn}"
    if feller >= 10 and rogn == "lite":
        return f"HOY RISIKO - {info}"
    if feller >= 15:
        return f"MODERAT - {info}"
    return f"Lav - {info}"


def send_push(tittel, melding, hoy_prio=False):
    url = f"https://ntfy.sh/{NTFY_TOPIC}"
    prio = "high" if hoy_prio else "default"
    r = requests.post(
        url,
        data=melding.encode("utf-8"),
        headers={
            "Title": tittel.encode("utf-8"),
            "Priority": prio,
            "Tags": "apple"
        },
        timeout=10
    )
    print(f"Push-status fra ntfy: {r.status_code}")


def main():
    obs = last_observasjoner()
    vips = hent_vips()
    ts = hent_met(LAT, LON, obs.get("hoyde_moh", DEFAULT_HOYDE_MOH))

    na = ts[0]["data"]["instant"]["details"]
    temp_na = na.get("air_temperature", 0)
    vind_na = na.get("wind_speed", 0)

    beskyttet, besk_tekst = vurder_beskyttelse(obs)
    risiko, regn_tid, vinduer = analyser_skurv(ts)
    moll = vurder_moll(obs)

    regn_str = regn_tid.strftime("%A kl. %H:%M") if regn_tid else "Ingen regn neste 48t"
    vindu_str = "\n- ".join(vinduer[:4]) if vinduer else "Ingen vinduer funnet"

    # Lagre status.json til mobilappen
    status_data = {
        "oppdatert": datetime.now().strftime("%d.%m.%Y kl. %H:%M"),
        "temp_na": temp_na,
        "vind_na": vind_na,
        "skurv_risiko": risiko,
        "beskyttet": beskyttet,
        "beskyttelse_tekst": besk_tekst,
        "forste_regn": regn_str,
        "sproytevinduer": vinduer[:8],
        "moll_status": moll,
        "vips_status": vips
    }
    with open("status.json", "w", encoding="utf-8") as f:
        json.dump(status_data, f, ensure_ascii=False, indent=2)

    melding = (
        f"Vaer na ved Uppheim: {temp_na}C, vind {vind_na} m/s\n\n"
        f"EPLESKURV (48t): {risiko}\n"
        f"Status felt: {besk_tekst}\n"
        f"Forste regn: {regn_str}\n\n"
        f"Beste sproytevinduer:\n- {vindu_str}\n\n"
        f"ROGNEBAERMOLL: {moll}\n"
        f"VIPS Kvam (5227): {vips}"
    )

    print("=== SPROYTEVARSLING UPPHEIM ===")
    print(melding)

    skurv_fare = ("HOY" in risiko or "MODERAT" in risiko) and not beskyttet
    moll_fare = "HOY RISIKO" in moll

    if TEST_MODUS or skurv_fare or moll_fare:
        tittel = "Sproytevarsel Uppheim (Test)"
        if not TEST_MODUS:
            tittel = "Sproytevarsel Uppheim: Vurder tiltak"
        send_push(tittel, melding, hoy_prio=("HOY" in risiko))


if __name__ == "__main__":
    main()
