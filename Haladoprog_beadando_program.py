#pip install streamlit plotly pandas numpy requests python-dotenv torch
#inditas: python -m streamlit run "elérési út"

#Molnár Ádám - MFG82Z
#Kiszel Attila - RHVSF6

import json
import os
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
import torch
from dotenv import load_dotenv
from plotly.subplots import make_subplots
from torch import nn

load_dotenv()
adafruitKulcs = os.environ.get("AIO_KEY")
alapUrl = "https://io.adafruit.com/api/v2/atka/feeds"
becslesFajl = Path(__file__).resolve().with_name("homerseklet_elorejelzes.json")
helyiIdozona = "Europe/Budapest"

frissitesiIdo = 60                              
oldalMeret, maxOldal = 1000, 50
parositasiTures = pd.Timedelta(minutes=2)       #ennyi eltérés lehet a 3 csatorna mérési ideje között
kiertekelesiTures = pd.Timedelta(minutes=5)
homersekletKorlat = (-40, 60)

ablakHossz = 12          #ennyi órát lát visszafelé az LSTM
minMinta = 24            #tanitáshoz szükséges mérések
tanitasiKorok = 300
finomhangoloKorok = 100
rejtettMeret = 32

csatornak = [
    dict(kulcs="homerseklet", nev="Hőmérséklet", egyseg="°C", tartomany=(-10, 50), szin="blue"),
    dict(kulcs="paratartalom", nev="Páratartalom", egyseg="%", tartomany=(0, 100), szin="green"),
    dict(kulcs="voc", nev="VOC Index", egyseg="", tartomany=(0, 500), szin="red"),
]
homersekletKulcs, fok = csatornak[0]["kulcs"], csatornak[0]["egyseg"]

st.set_page_config(page_title="Időjárás figyelő", layout="wide")


#HTTP-kapcsolatot ad vissza az Adafruit IO-hoz
@st.cache_resource
def kapcsolat():
    munkamenet = requests.Session()
    munkamenet.headers["X-AIO-Key"] = adafruitKulcs
    return munkamenet


#üres mérési táblázatot ad vissza, ha egy lekérés sikertelen
def uresTabla():
    return pd.DataFrame({"ido": pd.to_datetime([], utc=True), "ertek": [], "azonosito": []})


#egy feed méréseit kéri le egyszer az Adafruit IO-ról
def lekeres(kulcs, limit, veg=None):
    parameterek = {"limit": limit}
    if veg is not None:
        parameterek["end_time"] = veg.tz_convert("UTC").isoformat()
    try:
        valasz = kapcsolat().get(f"{alapUrl}/{kulcs}/data", params=parameterek, timeout=15)
        valasz.raise_for_status()
        meresek = valasz.json()
    except (requests.RequestException, ValueError) as hiba:
        naplo(f"Hiba ({kulcs}): {hiba}")
        return uresTabla()
    tabla = pd.DataFrame({
        "ido": pd.to_datetime([m["created_at"] for m in meresek], utc=True),
        "ertek": pd.to_numeric([m["value"] for m in meresek], errors="coerce"),
        "azonosito": [m["id"] for m in meresek],
    })
    return tabla.sort_values("ido", ignore_index=True)


#egy feed méréseit tölti le
def osszesLekerese(kulcs):
    oldalak, veg = [], None
    for _ in range(maxOldal):
        oldal = lekeres(kulcs, oldalMeret, veg)
        if oldal.empty or (veg is not None and oldal["ido"].iloc[0] >= veg):
            break
        oldalak.append(oldal)
        if len(oldal) < oldalMeret:
            break
        veg = oldal["ido"].iloc[0]
    if not oldalak:
        return uresTabla()
    return pd.concat(oldalak).drop_duplicates("azonosito").sort_values("ido", ignore_index=True)


#a 3 csatorna méréseit időpont szerint egy táblázatba párosítja
def osszefesules(tablak):
    eredmeny = tablak[0][["ido", "ertek"]].rename(columns={"ertek": csatornak[0]["kulcs"]})
    for csatorna, tabla in zip(csatornak[1:], tablak[1:]):
        if tabla.empty or eredmeny.empty:
            eredmeny[csatorna["kulcs"]] = np.nan
            continue
        jobbOldal = tabla[["ido", "ertek"]].rename(columns={"ertek": csatorna["kulcs"]})
        eredmeny = pd.merge_asof(eredmeny, jobbOldal, on="ido", direction="nearest", tolerance=parositasiTures)
    return eredmeny


#lekéri a legfrissebb méréseket
def ujAdatokLekerese():
    adatok = st.session_state.adatok
    friss = osszefesules([lekeres(c["kulcs"], 50) for c in csatornak])
    if not adatok.empty:
        friss = friss[friss["ido"] > adatok["ido"].iloc[-1]]
    if not friss.empty and friss.iloc[-1].isna().any() \
            and pd.Timestamp.now(tz="UTC") - friss["ido"].iloc[-1] < parositasiTures:
        friss = friss.iloc[:-1]
    if friss.empty:
        return
    st.session_state.adatok = friss.reset_index(drop=True) if adatok.empty \
        else pd.concat([adatok, friss], ignore_index=True)
    naplo(f"{len(friss)} új mérés érkezett.")
    becslesEllenorzese()



#naplóbejegyzést ad hozzá
def naplo(uzenet):
    bejegyzesek = st.session_state.setdefault("naploBejegyzesek", [])
    bejegyzesek.insert(0, f"[{datetime.now():%H:%M:%S}] {uzenet}")
    del bejegyzesek[100:]


#beállítja vagy törli az aktuális becslést
def becslesBeallitasa(becsles):
    st.session_state.becsles = becsles
    try:
        if becsles:
            mentes = {**becsles, "celIdo": becsles["celIdo"].isoformat(), "utan": becsles["utan"].isoformat(),
                      "gorbe": [[ido.isoformat(), ertek] for ido, ertek in becsles["gorbe"]]}
            becslesFajl.write_text(json.dumps(mentes, ensure_ascii=False), encoding="utf-8")
        else:
            becslesFajl.unlink(missing_ok=True)
    except OSError as hiba:
        naplo(f"Előrejelzés-fájl hiba: {hiba}")


#újraindításkor betölti a fájlba mentett becslést
def becslesBetoltese():
    try:
        mentett = json.loads(becslesFajl.read_text(encoding="utf-8"))
        return {**mentett, "ertek": float(mentett["ertek"]),
                "celIdo": pd.Timestamp(mentett["celIdo"]), "utan": pd.Timestamp(mentett["utan"]),
                "gorbe": [(pd.Timestamp(ido), float(ertek)) for ido, ertek in mentett["gorbe"]]}
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        naplo("A mentett előrejelzés hibás vagy régi formátumú, eldobom.")
        becslesFajl.unlink(missing_ok=True)
        return None


#ha már van mérés a becsült időpont után, összeveti vele a becslést, és kiszámolja a hibát
def becslesEllenorzese():
    becsles, adatok = st.session_state.becsles, st.session_state.adatok
    if not becsles or adatok.empty:
        return
    kesobbiek = adatok[adatok["ido"] > becsles["utan"]]
    if kesobbiek.empty:
        return
    sor = kesobbiek.iloc[0]
    mert = float(sor[homersekletKulcs])
    hiba = mert - becsles["ertek"]
    st.session_state.kiertekeles = dict(celIdo=becsles["celIdo"], becsult=becsles["ertek"],
                                        mertIdo=sor["ido"].tz_convert(helyiIdozona), mert=mert, hiba=hiba)
    naplo(f"Becslés ellenőrizve: {becsles['celIdo']:%m.%d. %H:%M}-ra {becsles['ertek']:.1f} {fok}-ot vártunk, "
          f"{sor['ido'].tz_convert(helyiIdozona):%H:%M}-kor {mert:.1f} {fok}-ot mértünk. Eltérés: {hiba:+.2f} {fok}.")
    becslesBeallitasa(None)


#következő óra hőmérsékletét becsüli
class HomersekletLstm(nn.Module):
    #létrehozza a hálózat rétegeit (bemenet: hőmérséklet + a nap órájának sin/cos jellemzője)
    def __init__(self, bemenetMeret=3, rejtett=rejtettMeret):
        super().__init__()
        self.lstm = nn.LSTM(bemenetMeret, rejtett, batch_first=True)
        self.kimenet = nn.Linear(rejtett, 1)

    def forward(self, bemenet):
        rejtettAllapotok, _ = self.lstm(bemenet)
        return self.kimenet(rejtettAllapotok[:, -1])


#a nap órájából két jellemzőt készít, hogy a modell tudja, hol tart a nap
def napszakJellemzok(idok):
    ora = np.array([ido.hour + ido.minute / 60 for ido in idok])
    szog = 2 * np.pi * ora / 24
    return np.column_stack([np.sin(szog), np.cos(szog)])


#óránkénti átlaghőmérséklet a mérésekből
def oraiSorozat(adatok):
    sorozat = adatok.set_index("ido")[homersekletKulcs].tz_convert(helyiIdozona).resample("1h").mean()
    return sorozat.iloc[:-1].interpolate(limit=3)


#tanító párokat készít
def tanitoAblakok(normalt, napszak):
    jellemzok = np.column_stack([normalt, napszak])
    bemenetek, celok = [], []
    for kezdet in range(len(normalt) - ablakHossz):
        ablak, cel = jellemzok[kezdet:kezdet + ablakHossz], normalt[kezdet + ablakHossz]
        if not (np.isnan(ablak).any() or np.isnan(cel)):
            bemenetek.append(ablak)
            celok.append(cel)
    return np.array(bemenetek, dtype=np.float32), np.array(celok, dtype=np.float32).reshape(-1, 1)


#a tanítási kört futtatja le
def tanitasFuttatasa(modell, optimalizalo, bemenet, cel, korok):
    hibaFuggveny = nn.MSELoss()
    modell.train()
    for _ in range(korok):
        optimalizalo.zero_grad()
        veszteseg = hibaFuggveny(modell(bemenet), cel)
        veszteseg.backward()
        optimalizalo.step()
    modell.eval()


#betanítja az LSTM-et
@st.cache_resource(max_entries=2, show_spinner="LSTM tanítása...")
def modellTanitasa(sorozat):
    torch.manual_seed(0)
    atlag, szoras = float(sorozat.mean()), float(sorozat.std()) or 1.0
    normalt = ((sorozat - atlag) / szoras).to_numpy()
    bemenet, cel = tanitoAblakok(normalt, napszakJellemzok(sorozat.index))
    if len(cel) < minMinta:
        return None
    bemenet, cel = torch.from_numpy(bemenet), torch.from_numpy(cel)
    hatar = int(len(cel) * 0.8)

    modell = HomersekletLstm()
    optimalizalo = torch.optim.Adam(modell.parameters(), lr=0.01)
    tanitasFuttatasa(modell, optimalizalo, bemenet[:hatar], cel[:hatar], tanitasiKorok)
    with torch.no_grad():
        lstmHiba = float((modell(bemenet[hatar:]) - cel[hatar:]).abs().mean()) * szoras
    naivHiba = float((bemenet[hatar:, -1, :1] - cel[hatar:]).abs().mean()) * szoras
    tanitasFuttatasa(modell, optimalizalo, bemenet, cel, finomhangoloKorok)
    return dict(modell=modell, atlag=atlag, szoras=szoras, lstmHiba=lstmHiba, naivHiba=naivHiba, mintak=len(cel))


def gorgetoElorejelzes(tanitott, sorozat, lepesek):
    atlag, szoras = tanitott["atlag"], tanitott["szoras"]
    ertekek = list(((sorozat.ffill().bfill() - atlag) / szoras).to_numpy()[-ablakHossz:])
    idok = list(sorozat.index[-ablakHossz:])
    with torch.no_grad():
        for _ in range(lepesek):
            ablak = np.column_stack([ertekek[-ablakHossz:], napszakJellemzok(idok[-ablakHossz:])])
            ertekek.append(tanitott["modell"](torch.tensor(ablak[None], dtype=torch.float32)).item())
            idok.append(idok[-1] + pd.Timedelta(hours=1))
    becsult = np.clip(np.array(ertekek[ablakHossz:]) * szoras + atlag, *homersekletKorlat)
    return pd.Series(becsult, index=idok[ablakHossz:])


#becslés feltételek teljesülése
def becslesElokeszitese():
    adatok = st.session_state.adatok
    sorozat = oraiSorozat(adatok) if not adatok.empty else pd.Series(dtype=float)
    szukseges = ablakHossz + minMinta + 1
    if sorozat.notna().sum() < szukseges:
        st.warning(f"Kevés adat az LSTM-hez: legalább {szukseges} óra mérés kell, most {sorozat.notna().sum()} óra van.")
        return None, None
    tanitott = modellTanitasa(sorozat)
    if tanitott is None:
        st.warning("Nem lehet elég tanító mintát készíteni.")
        return None, None
    naplo(f"A modell {tanitott['mintak']} mintán tanult. Ellenőrzéskor átlagosan {tanitott['lstmHiba']:.2f} {fok}-ot "
          f"tévedett.")
    return sorozat, tanitott


#előrejelzést készít a megadott óráig
def elorejelzesKeszitese(celOra, utolsoOra=None):
    sorozat, tanitott = becslesElokeszitese()
    if sorozat is None:
        return None, None
    lepesek = int((max(celOra, utolsoOra or celOra) - sorozat.index[-1]) / pd.Timedelta(hours=1))
    if lepesek > 72:
        st.warning("Az utolsó mérés több napja volt, a becslés nagyon bizonytalan.")
    gorbe = gorgetoElorejelzes(tanitott, sorozat, lepesek)
    gorbe.index = gorbe.index + pd.Timedelta(minutes=30)
    return gorbe[gorbe.index > st.session_state.adatok["ido"].iloc[-1]], tanitott


#elmenti a becslést
def becslesRogzitese(cimke, celIdo, gorbe, minimum, maximum):
    becslesBeallitasa(dict(cimke=cimke, celIdo=celIdo, utan=celIdo - kiertekelesiTures, ertek=float(gorbe[celIdo]),
                           minimum=float(minimum), maximum=float(maximum),
                           gorbe=[(ido, float(e)) for ido, e in gorbe.items()]))
    st.session_state.kiertekeles = None


#a következő óra átlaghőmérsékletét becsüli, a min - max a modell átlagos tévedésével számolt sáv
def kovetkezoOraBecslese():
    celOra = pd.Timestamp.now(tz=helyiIdozona).floor("h") + pd.Timedelta(hours=1)
    gorbe, tanitott = elorejelzesKeszitese(celOra)
    if gorbe is None:
        return
    celIdo = celOra + pd.Timedelta(minutes=30)
    ertek, tures = float(gorbe[celIdo]), tanitott["lstmHiba"]
    becslesRogzitese("Következő óra becslése", celIdo, gorbe, ertek - tures, ertek + tures)
    naplo(f"Új becslés: {celOra:%H:%M} és {celOra + pd.Timedelta(hours=1):%H:%M} között várhatóan {ertek:.1f} {fok} lesz "
          f"(nagyjából {ertek - tures:.1f} és {ertek + tures:.1f} {fok} között).")


#a holnapi nap min - max hőmérséklete
def holnapiBecsles():
    most = pd.Timestamp.now(tz=helyiIdozona)
    holnap = (most + pd.Timedelta(days=1)).normalize()
    celOra = most.floor("h") + pd.Timedelta(hours=24)
    gorbe, _ = elorejelzesKeszitese(celOra, utolsoOra=holnap + pd.Timedelta(hours=23))
    if gorbe is None:
        return
    holnapi = gorbe[gorbe.index.normalize() == holnap]
    celIdo = celOra + pd.Timedelta(minutes=30)
    becslesRogzitese("Holnapi hőmérséklet becslése", celIdo, gorbe, holnapi.min(), holnapi.max())
    naplo(f"Új becslés holnapra ({holnap:%m.%d.}): a hőmérséklet {holnapi.min():.1f} és {holnapi.max():.1f} {fok} "
          f"között várható, átlagosan {holnapi.mean():.1f} {fok}. Holnap {celIdo:%H:%M} körül várhatóan "
          f"{gorbe[celIdo]:.1f} {fok} lesz.")



#az első indításakor betölti az összes mérést és a becslést
def allapotInditasa():
    if "adatok" in st.session_state:
        return
    st.session_state.update(meresFut=True, kiertekeles=None, utolsoLekeres=time.time())
    with st.spinner("Az összes eddigi adat betöltése..."):
        st.session_state.adatok = osszefesules([osszesLekerese(c["kulcs"]) for c in csatornak])
    adatok = st.session_state.adatok
    if adatok.empty:
        naplo("Nem sikerült korábbi adatokat betölteni.")
    else:
        elso, utolso = (adatok["ido"].iloc[i].tz_convert(helyiIdozona) for i in (0, -1))
        naplo(f"{len(adatok)} mérés betöltve: {elso:%Y-%m-%d %H:%M} – {utolso:%Y-%m-%d %H:%M}")
    st.session_state.becsles = becslesBetoltese()
    becslesEllenorzese()


#oldalsáv gombjai
def oldalsav():
    with st.sidebar:
        st.header("Vezérlés")
        if st.button("Mérés indítása"):
            st.session_state.meresFut = True
            naplo("Mérés újraindítva.")
        if st.button("Mérés leállítása"):
            st.session_state.meresFut = False
            naplo("Mérés szüneteltetve.")
        st.caption("Mérés: " + ("fut" if st.session_state.meresFut else "szüneteltetve"))
        if st.button("Következő óra"):
            kovetkezoOraBecslese()
        if st.button("Holnapi hőmérséklet"):
            holnapiBecsles()
        if st.button("Becslések törlése"):
            becslesBeallitasa(None)
            st.session_state.kiertekeles = None
            naplo("A becslések törölve.")


#a legutóbbi mérés értékei kártyákon, az előző méréshez képesti változással
def aktualisErtekek(adatok):
    oszlopok = st.columns(len(csatornak) + 1)
    for oszlop, csatorna in zip(oszlopok, csatornak):
        ertekek = adatok[csatorna["kulcs"]].dropna()
        if ertekek.empty:
            oszlop.metric(csatorna["nev"], "—")
            continue
        valtozas = f"{ertekek.iloc[-1] - ertekek.iloc[-2]:+.2f}" if len(ertekek) > 1 else None
        oszlop.metric(csatorna["nev"], f"{ertekek.iloc[-1]:.2f} {csatorna['egyseg']}".strip(), valtozas)
    oszlopok[-1].metric("Utolsó mérés", f"{adatok['ido'].iloc[-1].tz_convert(helyiIdozona):%m.%d %H:%M}")


#az aktuális becslés és a legutóbbi kiértékelés szövege
def becslesPanel():
    becsles, kiertekeles = st.session_state.becsles, st.session_state.kiertekeles
    if becsles and "minimum" in becsles:
        st.write(f"{becsles['cimke']}: minimum: {becsles['minimum']:.1f} {fok}, "
                f"maximum: {becsles['maximum']:.1f} {fok}.")
    if kiertekeles:
        szazalek = (f" ({abs(kiertekeles['hiba']) / abs(kiertekeles['mert']) * 100:.1f}%)"
                    if abs(kiertekeles["mert"]) >= 0.5 else "")
        st.success(f"Becslés (~{kiertekeles['celIdo']:%m-%d %H:%M}): {kiertekeles['becsult']:.2f}{fok} | "
                   f"Mért ({kiertekeles['mertIdo']:%H:%M}): {kiertekeles['mert']:.2f}{fok} | "
                   f"**Hiba: {kiertekeles['hiba']:+.2f}{fok}{szazalek}**")


#három grafikon a becsléssel és a kiértékeléssel együtt
def abraKeszitese(adatok):
    idok = adatok["ido"].dt.tz_convert(helyiIdozona)
    mod = "lines+markers" if len(adatok) <= 200 else "lines"
    abra = make_subplots(rows=len(csatornak), cols=1, shared_xaxes=True, vertical_spacing=0.04)
    for sorSzam, csatorna in enumerate(csatornak, start=1):
        abra.add_trace(go.Scatter(x=idok, y=adatok[csatorna["kulcs"]], mode=mod, name=f"Mért {csatorna['nev']}",
                                  line=dict(color=csatorna["szin"], width=1), marker=dict(size=4)),
                       row=sorSzam, col=1)
        felirat = f"{csatorna['nev']} ({csatorna['egyseg']})" if csatorna["egyseg"] else csatorna["nev"]
        abra.update_yaxes(title_text=felirat, range=list(csatorna["tartomany"]), row=sorSzam, col=1)

    becsles, kiertekeles = st.session_state.becsles, st.session_state.kiertekeles
    if becsles:
        gorbeIdok = [idok.iloc[-1]] + [ido for ido, _ in becsles["gorbe"]]
        gorbeErtekek = [adatok[homersekletKulcs].iloc[-1]] + [ertek for _, ertek in becsles["gorbe"]]
        abra.add_trace(go.Scatter(x=gorbeIdok, y=gorbeErtekek, mode="lines", name=becsles["cimke"],
                                  line=dict(color="magenta", dash="dash", width=2)), row=1, col=1)
        abra.add_trace(go.Scatter(x=[becsles["celIdo"]], y=[becsles["ertek"]], mode="markers",
                                  marker=dict(symbol="star", size=16, color="red"),
                                  name=f"Jósolt ({becsles['celIdo']:%m.%d %H:%M}): {becsles['ertek']:.2f}{fok}"),
                       row=1, col=1)
    if kiertekeles:
        abra.add_trace(go.Scatter(x=[kiertekeles["celIdo"], kiertekeles["mertIdo"]],
                                  y=[kiertekeles["becsult"], kiertekeles["mert"]], mode="lines+markers",
                                  line=dict(color="darkorange", dash="dot", width=3),
                                  marker=dict(symbol=["star", "circle"], size=[14, 8], color=["red", "darkorange"]),
                                  name=f"Hiba: {kiertekeles['hiba']:+.2f}{fok}"), row=1, col=1)

    abra.update_xaxes(title_text="Idő", row=len(csatornak), col=1)
    abra.update_layout(height=780, margin=dict(l=10, r=10, t=10, b=10), uirevision="allando",
                       legend=dict(orientation="h", yanchor="bottom", y=1.01, x=0))
    return abra


#új adatot kér le és frissíti a diagrammot
@st.fragment(run_every=frissitesiIdo)
def eloNezet():
    if st.session_state.meresFut and time.time() - st.session_state.utolsoLekeres >= frissitesiIdo - 1:
        st.session_state.utolsoLekeres = time.time()
        ujAdatokLekerese()
    adatok = st.session_state.adatok
    if adatok.empty:
        st.warning("Nincs megjeleníthető adat.")
        return
    aktualisErtekek(adatok)
    becslesPanel()
    st.plotly_chart(abraKeszitese(adatok), key="grafikon")
    with st.expander("Napló"):
        st.text("\n".join(st.session_state.get("naploBejegyzesek", [])[:30]) or "—")


st.title("Szenzoradatok")
allapotInditasa()
oldalsav()
eloNezet()