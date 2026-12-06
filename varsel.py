import json
import os
import re
import requests
from datetime import datetime, date

# --- KONFIGURASJON FOR SPRØYTEVARSLING UPPHEIM ---
NTFY_TOPIC = "Sproytevarsel_Uppheim5630"
TEST_MODUS = False

VIPS_URL = (
    "https://www.vips-landbruk.no/vipslogicproxy/rest/"
    "vipsmobile/presentasjoner?locale=nb&varselIder=5227"
)
NIBIO_MOLL_URL = "https://www.vips-landbruk.no/applefruitmoth/"

# Eksakte koordinater for Uppheim (Haukåsvegen 13, Strandebarm)
LAT = 60.2757
LON = 5.9985
DEFAULT_HOYDE_MOH = 34

MAX_VIND = 3.0
MIN_NEDBOR = 0.5
MIN_TEMP_SKURV = 6.5
MIN_TORKETID_TIMER = 3   # Timer opphold etter sprøyting
MAX_MM_KONTAKT = 25.0    # Avvaskingsgrense kontaktmiddel
MAX_MM_SYSTEMISK = 40.0  # Avvaskingsgrense systemisk middel
FROST_GRENSE = 1.0       # Frostvarsel i rød knopp / blomstring / kart
EPLEVIKLER_TEMP = 15.0   # Kveldstemp kl. 20-22
# ------------------------------------------------


def last_json(filnavn, standard):
    if os.path.exists(filnavn):
        try:
            with open(filnavn, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return standard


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


def hent_nibio_moll():
    try:
        r = requests.get(NIBIO_MOLL_URL, timeout=15)
        r.raise_for_status()
        tekst = re.sub(r"<[^>]+>", " ", r.text)
        tekst = re.sub(r"\s+", " ", tekst).lower()
        aar = str(date.today().year)
        if aar in tekst and ("fare for angrep" in tekst or "kraftig angrep" in tekst):
            return f"NIBIO ({aar}): Varsler fare for angrep"
        if aar in tekst and ("ikkje fare" in tekst or "ikke fare" in tekst or "liten fare" in tekst):
            return f"NIBIO ({aar}): Lav/ingen fare varslet"
        return "NIBIO/VIPS: Ingen aktiv prognose for inneværende år ennå"
    except Exception:
        return "NIBIO/VIPS: Kunne ikke lese prognoseside automatisk"


def hent_met(lat, lon, alt):
    url = (
        f"https://api.met.no/weatherapi/locationforecast/"
        f"2.0/compact?lat={lat}&lon={lon}&altitude={alt}"
    )
    headers = {"User-Agent": "SproytevarslingUppheim/2.0"}
    r = requests.get(url, headers=headers, timeout=15)
    r.raise_for_status()
    return r.json()["properties"]["timeseries"]


def oppdater_avvasking(obs, forrige_status, ts):
    siste_dato = obs.get("siste_sproyting_dato", "")
    forrige_dato = forrige_status.get("logget_sproytedato", "")
    mm_totalt = float(forrige_status.get("nedbor_siden_sproyting_mm", 0.0))
    sist_logget_tid = forrige_status.get("sist_nedbor_tid", "")

    # Nullstill hvis brukeren har registrert en ny sprøytedato
    if siste_dato != forrige_dato:
        mm_totalt = 0.0
        sist_logget_tid = ""

    # Legg til estimert nedbør fra inneværende time hvis vi ikke allerede har logget den
    na_tid = ts[0]["time"]
    if na_tid != sist_logget_tid and "next_1_hours" in ts[0]["data"]:
        mm_na = ts[0]["data"]["next_1_hours"]["details"].get("precipitation_amount", 0.0)
        mm_totalt = round(mm_totalt + float(mm_na), 1)
        sist_logget_tid = na_tid

    return mm_totalt, sist_logget_tid


def vurder_beskyttelse(obs, mm_siden_sproyting):
    try:
        sist = date.fromisoformat(obs["siste_sproyting_dato"])
        dager = (date.today() - sist).days
        er_sys = obs.get("sproytemiddel_type") == "systemisk"
        maks_dager = 10 if er_sys else 7
        maks_mm = MAX_MM_SYSTEMISK if er_sys else MAX_MM_KONTAKT

        if dager < 0:
            return False, "Fremtidig sprøytedato registrert"
        if mm_siden_sproyting >= maks_mm:
            return False, f"Utvasket ({mm_siden_sproyting:.1f}/{maks_mm:.0f} mm regn, {dager} dager)"
        if dager < maks_dager:
            return True, f"Beskyttet ({dager}/{maks_dager} dager • {mm_siden_sproyting:.1f}/{maks_mm:.0f} mm)"
        return False, f"Utlopt ({dager} dager • {mm_siden_sproyting:.1f} mm regn)"
    except Exception:
        return False, "Ingen sproytedato registrert"


def analyser_vaer(ts, stadium):
    vate = 0
    temp_sum = 0.0
    regn_start = None
    vinduer = []
    graf_data = []
    min_temp = 99.0
    min_temp_tid = None
    eplevikler_kvelder = []

    timer = ts[:48]
    nedbor_liste = []
    for entry in timer:
        nedbor = 0.0
        if "next_1_hours" in entry["data"]:
            nedbor = entry["data"]["next_1_hours"]["details"].get("precipitation_amount", 0.0)
        nedbor_liste.append(nedbor)

    for i, entry in enumerate(timer):
        tid_iso = entry["time"].replace("Z", "+00:00")
        tid = datetime.fromisoformat(tid_iso).astimezone()
        det = entry["data"]["instant"]["details"]
        temp = det.get("air_temperature", 0.0)
        vind = det.get("wind_speed", 0.0)
        fukt = det.get("relative_humidity", 0.0)
        nedbor = nedbor_liste[i]

        if temp < min_temp:
            min_temp = temp
            min_temp_tid = tid

        if 20 <= tid.hour <= 22 and temp >= EPLEVIKLER_TEMP:
            eplevikler_kvelder.append(f"{tid.strftime('%a %H:%M')} ({temp:.1f}C)")

        if nedbor >= MIN_NEDBOR and regn_start is None:
            regn_start = tid

        if nedbor >= MIN_NEDBOR or fukt >= 92:
            vate += 1
            temp_sum += temp
        elif vate < 6:
            vate = 0
            temp_sum = 0.0

        # Beregn sammenhengende tørketid (timer med < 0.2 mm etter denne timen)
        torketid = 0
        for j in range(i + 1, len(timer)):
            if nedbor_liste[j] < 0.2:
                torketid += 1
            else:
                break

        ok_tid = 6 <= tid.hour <= 22
        godkjent = (
            nedbor == 0
            and vind <= MAX_VIND
            and temp >= 6.0
            and ok_tid
            and torketid >= MIN_TORKETID_TIMER
        )

        if godkjent:
            torke_tekst = f"{torketid}t+ tørketid" if torketid >= 6 else f"{torketid}t tørketid"
            vinduer.append(f"{tid.strftime('%a %H:%M')} • {vind} m/s • {temp:.1f}C ({torke_tekst})")

        graf_data.append({
            "tid": tid.strftime("%a %H"),
            "temp": round(temp, 1),
            "vind": round(vind, 1),
            "nedbor": round(nedbor, 1),
            "godkjent": godkjent,
            "torketid": torketid
        })

    risiko = "LAV"
    if vate >= 6:
        snitt = temp_sum / vate
        if snitt >= MIN_TEMP_SKURV:
            if (snitt >= 15 and vate >= 9) or (snitt >= 10 and vate >= 13) or (snitt >= 7 and vate >= 18):
                risiko = f"HOY ({vate}t fukt, snitt {snitt:.1f}C)"
            elif vate >= 8:
                risiko = f"MODERAT ({vate}t fukt, snitt {snitt:.1f}C)"

    frost_fare = stadium in ("rod_knopp", "blomstring", "kart") and min_temp <= FROST_GRENSE
    frost_tekst = (
        f"FROSTFARE: {min_temp:.1f}C ({min_temp_tid.strftime('%a kl. %H:%M')})"
        if frost_fare
        else f"Ingen frostfare (laveste {min_temp:.1f}C)"
    )

    if eplevikler_kvelder:
        vikler_tekst = f"AKTIV ({len(eplevikler_kvelder)} varme kvelder >= 15C, f.eks. {eplevikler_kvelder[0]})"
    else:
        vikler_tekst = "Lav aktivitet (kveldstemp < 15C)"

    return risiko, regn_start, vinduer, graf_data, frost_fare, frost_tekst, vikler_tekst


def vurder_moll(obs, nibio_tekst):
    rogn = obs.get("rognebaer_setting", "ukjent")
    nibio_fare = "fare for angrep" in nibio_tekst.lower()

    if nibio_fare and rogn == "lite":
        return f"HOY RISIKO (NIBIO varsler fare + lite rogn lokalt)"
    if nibio_fare or rogn == "lite":
        return f"MODERAT/VURDER (NIBIO: {'fare' if nibio_fare else 'avvent'} | Lokalt: {rogn} rogn)"
    if rogn in ("middels", "mye"):
        return f"Lav (Lokalt: {rogn} rogn)"
    return "Avventer (legg inn lokal rognebærsetting til våren)"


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
    obs = last_json("observasjoner.json", {
        "gaard": "Uppheim",
        "hoyde_moh": DEFAULT_HOYDE_MOH,
        "utviklingsstadium": "vinterhvile",
        "siste_sproyting_dato": "2027-04-01",
        "sproytemiddel_type": "kontakt",
        "rognebaer_setting": "ukjent"
    })
    forrige_status = last_json("status.json", {})

    vips = hent_vips()
    nibio_moll = hent_nibio_moll()
    ts = hent_met(LAT, LON, obs.get("hoyde_moh", DEFAULT_HOYDE_MOH))

    stadium = obs.get("utviklingsstadium", "vinterhvile")
    mm_siden, sist_nedbor_tid = oppdater_avvasking(obs, forrige_status, ts)
    beskyttet, besk_tekst = vurder_beskyttelse(obs, mm_siden)

    risiko, regn_tid, vinduer, graf_data, frost_fare, frost_tekst, vikler_tekst = analyser_vaer(ts, stadium)
    moll_samlet = vurder_moll(obs, nibio_moll)

    na = ts[0]["data"]["instant"]["details"]
    temp_na = na.get("air_temperature", 0)
    vind_na = na.get("wind_speed", 0)

    regn_str = regn_tid.strftime("%A kl. %H:%M") if regn_tid else "Ingen regn neste 48t"
    vindu_str = "\n- ".join(vinduer[:4]) if vinduer else "Ingen vinduer med >= 3t tørketid"

    status_data = {
        "oppdatert": datetime.now().strftime("%d.%m.%Y kl. %H:%M"),
        "temp_na": temp_na,
        "vind_na": vind_na,
        "utviklingsstadium": stadium,
        "skurv_risiko": risiko,
        "beskyttet": beskyttet,
        "beskyttelse_tekst": besk_tekst,
        "logget_sproytedato": obs.get("siste_sproyting_dato", ""),
        "nedbor_siden_sproyting_mm": mm_siden,
        "sist_nedbor_tid": sist_nedbor_tid,
        "forste_regn": regn_str,
        "sproytevinduer": vinduer[:8],
        "frost_fare": frost_fare,
        "frost_tekst": frost_tekst,
        "eplevikler_status": vikler_tekst,
        "nibio_moll": nibio_moll,
        "moll_status": moll_samlet,
        "vips_status": vips,
        "graf_data": graf_data
    }
    with open("status.json", "w", encoding="utf-8") as f:
        json.dump(status_data, f, ensure_ascii=False, indent=2)

    melding = (
        f"Vaer na ved Uppheim: {temp_na}C, vind {vind_na} m/s\n"
        f"Stadium: {stadium}\n\n"
        f"EPLESKURV (48t): {risiko}\n"
        f"Status felt: {besk_tekst}\n"
        f"Forste regn: {regn_str}\n"
        f"FROST: {frost_tekst}\n\n"
        f"Beste sproytevinduer (>=3t torketid):\n- {vindu_str}\n\n"
        f"ROGNEBAERMOLL: {moll_samlet}\n"
        f"EPLEVIKLER: {vikler_tekst}\n"
        f"VIPS Kvam (5227): {vips}"
    )

    print("=== SPROYTEVARSLING UPPHEIM ===")
    print(melding)

    aktiv_sesong = stadium not in ("vinterhvile", "etter_hosting")
    skurv_fare = aktiv_sesong and ("HOY" in risiko or "MODERAT" in risiko) and not beskyttet
    moll_fare = aktiv_sesong and ("HOY RISIKO" in moll_samlet)

    if TEST_MODUS or frost_fare or skurv_fare or moll_fare:
        tittel = "FROSTVARSEL Uppheim!" if frost_fare else "Sproytevarsel Uppheim: Vurder tiltak"
        if TEST_MODUS:
            tittel = "Sproytevarsel Uppheim (Test)"
        send_push(tittel, melding, hoy_prio=(frost_fare or "HOY" in risiko))


if __name__ == "__main__":
    main()
