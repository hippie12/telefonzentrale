"""Test: Google/Outlook.com als Quelle, Vorschläge mit Freigabe, Verlauf.

Aufruf (Linux, im Projektordner):  python3 tests/test_kontakte.py
Läuft in einem temporären Ordner, ohne Netz, berührt keine echten Daten.
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="kttest-")
os.environ["TZ_DATEN"] = os.path.join(TMP, "daten.json")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from telefonzentrale import kontakte as kt  # noqa: E402


class FakeAmi:
    def __init__(self):
        self.d = {}

    def db_familie(self, f):
        return dict(self.d)

    def db_setzen(self, f, k, v):
        self.d[k] = v

    def db_loeschen(self, f, k):
        self.d.pop(k, None)


def pruef(titel, bed):
    print(("OK      " if bed else "FEHLER  ") + titel)
    if not bed:
        sys.exit(1)


# --- Auswertung der Antworten von Google und Microsoft (ohne Netz) ---------
def fake_http(url, daten=None, token=None, zeitlimit=20):
    if "oauth2" in url or "login.microsoftonline" in url:
        return {"access_token": "a", "refresh_token": "neu-rt"}
    if "contactGroups?" in url:
        return {"contactGroups": [{"resourceName": "contactGroups/abc", "name": "Telefonanlage"},
                                  {"resourceName": "contactGroups/xyz", "name": "Andere"}]}
    if "contactGroups/abc" in url:
        return {"memberResourceNames": ["people/1", "people/2"]}
    if "people:batchGet" in url:
        return {"responses": [
            {"person": {"names": [{"displayName": "Oma <Erna>"}],
                        "phoneNumbers": [{"value": "0821 111111", "canonicalForm": "+49821111111"}, {"value": "**610"}]}},
            {"person": {"names": [{"displayName": "Praxis"}], "phoneNumbers": [{"value": "0170 2222222"}]}}]}
    if "graph.microsoft.com" in url:
        if "skip" in url:
            return {"value": [{"displayName": "Seite zwei", "mobilePhone": "0171 4444444", "categories": ["telefonanlage"]}]}
        return {"value": [{"displayName": "Klempner", "businessPhones": ["+49 821 333333"], "categories": ["Telefonanlage"]},
                          {"displayName": "Privat", "mobilePhone": "0160 9999999", "categories": ["Familie"]}],
                "@odata.nextLink": "https://graph.microsoft.com/v1.0/me/contacts?skip=1"}
    raise AssertionError(url)


echt_http = kt._http
kt._http = fake_http
g = kt.google_holen({"client_id": "x", "client_secret": "y", "refresh_token": "z", "gruppe": "Telefonanlage"})
pruef("Google: Label-Mitglieder mit Nummern, +49 → 0, Name bereinigt, **610 übersprungen",
      g == {"0821111111": "Oma Erna", "01702222222": "Praxis"})
kt._schreiben(kt.zugang_pfad("microsoft"), {"client_id": "x", "refresh_token": "alt"})
z = kt._lesen(kt.zugang_pfad("microsoft"), {})
m = kt.microsoft_holen(z)
pruef("Microsoft: nur Kategorie Telefonanlage (auch kleingeschrieben), mehrere Seiten",
      m == {"0821333333": "Klempner", "01714444444": "Seite zwei"})
pruef("Microsoft: erneuerter Schlüssel wird gespeichert", kt._lesen(kt.zugang_pfad("microsoft"), {})["refresh_token"] == "neu-rt")
kt._http = echt_http
os.unlink(kt.zugang_pfad("microsoft"))

# --- Vorschläge und Freigabe ----------------------------------------------
kt._schreiben(kt.zugang_pfad("google"), {"gruppe": "Telefonanlage"})
A = FakeAmi()
A.d = {"0821111111": "Oma", "0821555555": "Klempner"}
kt.verlauf_ausgangsstand(A.d)
pruef("Ausgangsstand im Verlauf", len(kt.verlauf()) == 2)

quelle = {"0821111111": "Oma Erna", "01702222222": "Praxis", "0821666666": "Bäcker"}
st = kt.abrufen("google", holen=lambda z: dict(quelle))
pruef("Abruf ändert das Telefonbuch nicht", st["ok"] and A.d == {"0821111111": "Oma", "0821555555": "Klempner"})
v = kt.vorschlaege(A.d)
arten = {(x["nummer"], x["art"]) for x in v}
pruef("Vorschläge: 2 neu, 1 Name geändert", arten == {("01702222222", "neu"), ("0821666666", "neu"), ("0821111111", "aendern")})

praxis = next(x for x in v if x["nummer"] == "01702222222")
kt.annehmen(A, praxis)
pruef("annehmen übernimmt ins Telefonbuch", A.d.get("01702222222") == "Praxis")
baecker = next(x for x in v if x["nummer"] == "0821666666")
kt.annehmen(A, baecker, name="Bäckerei Müller")
pruef("annehmen mit geändertem Namen", A.d.get("0821666666") == "Bäckerei Müller")
oma = next(x for x in v if x["nummer"] == "0821111111")
kt.ablehnen(oma["schluessel"])
pruef("nach Annehmen/Ablehnen keine offenen Vorschläge (auch nicht für den angepassten Namen)", kt.vorschlaege(A.d) == [])

quelle["0821111111"] = "Erna Huber"
kt.abrufen("google", holen=lambda z: dict(quelle))
v = kt.vorschlaege(A.d)
pruef("abgelehnter Vorschlag kommt wieder, wenn sich die Quelle erneut ändert",
      [(x["nummer"], x["vorschlag"]) for x in v] == [("0821111111", "Erna Huber")])
kt.annehmen(A, v[0])

del quelle["01702222222"]
kt.abrufen("google", holen=lambda z: dict(quelle))
v = kt.vorschlaege(A.d)
pruef("in der Quelle entfernt → Vorschlag 'entfernt'", [(x["nummer"], x["art"]) for x in v] == [("01702222222", "entfernt")])
kt.annehmen(A, v[0])
pruef("Annehmen entfernt aus dem Telefonbuch", "01702222222" not in A.d and kt.vorschlaege(A.d) == [])
pruef("Eintrag, der nie aus der Quelle kam, bleibt unberührt", A.d.get("0821555555") == "Klempner")

st = kt.abrufen("google", holen=lambda z: {})
pruef("plötzlich leere Gruppe → alter Stand bleibt, Warnung", not st["ok"] and st["eintraege"])


def kaputt(z):
    raise kt.QuellenFehler("HTTP 401: invalid_grant")


st = kt.abrufen("google", holen=kaputt)
pruef("Fehler beim Abruf wird gemeldet, Stand bleibt", not st["ok"] and "invalid_grant" in st["meldung"] and st["eintraege"])

# --- Verlauf ----------------------------------------------------------------
vl = kt.verlauf("0821111111")
pruef("Verlauf je Nummer, neueste zuerst, mit Herkunft",
      [e["neu"] for e in vl] == ["Erna Huber", "Oma"] and "Google" in vl[0]["quelle"])
alt = vl[-1]
kt.telefonbuch_setzen(A, "0821111111", alt["neu"], "Verlauf: wiederhergestellt")
pruef("Wiederherstellen einer alten Version", A.d["0821111111"] == "Oma" and kt.verlauf("0821111111")[0]["quelle"].startswith("Verlauf"))
pruef("gelöschter Eintrag im Verlauf (neu = None)", kt.verlauf("01702222222")[0]["neu"] is None)
print("ALLE TESTS BESTANDEN")
