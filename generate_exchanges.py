#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["rdflib>=7"]
# ///
"""Générateur n° 1 — échanges contrôleur–pilote tirés du fichier OWL.

    uv run generate_exchanges.py -n 20                      # texte lisible
    uv run generate_exchanges.py -n 10000 --region fr_north --out echanges.jsonl
    uv run generate_exchanges.py --list-regions

Ce script est un INTERPRÈTE : il ne connaît aucune commande, formulation,
valeur, liste ni fréquence, et pas davantage la façon de prononcer un nombre,
d'assembler une piste ou d'ordonner un tour de parole. Tout cela est lu dans
`atc_ontology.owl` :

    quoi dire      commandes, formulations, conditions, éléments d'un tour ;
    quelle valeur  plages, registres, composantes et variantes, distributions
                   et registres de chaque région ;
    comment dire   tables de prononciation, manières de lire, morceaux ordonnés
                   de chaque façon de dire, avec leurs conditions ;
    dans quel ordre   ordres de tour, tirages, place des éléments qui s'y glissent ;
    en plus        précisions greffées, auto-correction, urgences, erreurs de
                   collationnement.

Il sait seulement exécuter ces descriptions : tirer au sort selon un poids,
chercher un mot dans une table, calculer un quotient ou un reste, tester une
condition, remplir un gabarit, concaténer.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from rdflib import BNode, Graph, URIRef
from rdflib.collection import Collection
from rdflib.namespace import OWL, RDF, RDFS

NS = "http://steak-atc.org/ontologie#"
HERE = Path(__file__).resolve().parent
SLOT = re.compile(r"\{(\w+)\}")
TOKEN = re.compile(r"\[([^\]]*)\]|\{(\w+)\}|([^\[\{]+)")
SEP = " — "                  # séparateur des colonnes d'une ligne de registre
NUMERIC_OPS = ("egalA", "auMoins", "auPlus", "multipleDe")


def A(local: str) -> URIRef:
    return URIRef(NS + local)


def loc(x) -> str:
    return str(x)[len(NS):] if x is not None and str(x).startswith(NS) else ""


def fold(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").lower().strip()


class Val:
    """Une valeur tirée : son type, son écriture exacte, ses composantes, sa variante."""
    __slots__ = ("kind", "canon", "comps", "var", "said")

    def __init__(self, kind, canon, comps=None, var=None):
        self.kind, self.canon, self.comps, self.var = kind, str(canon), comps or {}, var
        self.said = None             # mots déjà choisis, redits tels quels par l'autre locuteur


# ── Lecture de l'ontologie ───────────────────────────────────────────────────
class Ontology:
    """Tout ce que le générateur sait, lu dans le fichier OWL."""

    def __init__(self, path: Path):
        g = self.g = Graph()
        g.parse(str(path), format="turtle" if Path(path).suffix == ".ttl" else "xml")
        self._words: dict[str, list[str]] = {}
        self._span: dict[str, list[float]] = {}
        self.param = {self.val(p, "nomTechnique"): self.num(p, "valeur")
                      for t in ("Probabilite", "ParametreDeGeneration") for p in self.typed(t)}
        self._speech()
        self._kinds()
        self._commands()
        self._rules()
        self._errors()
        self._turn()
        self._extras()
        self._geography()

    # accès élémentaires
    def val(self, s, p, default=None):
        v = self.g.value(s if isinstance(s, URIRef) else A(s), A(p))
        return default if v is None else str(v)

    def num(self, s, p, default=None):
        try:
            return float(self.val(s, p))
        except (TypeError, ValueError):
            return default

    def name_of(self, x):
        return self.val(x, "nomTechnique") if x is not None else None

    def flag(self, s, p) -> bool:
        return self.val(s, p) == "true"

    def vals(self, s, p) -> list[str]:
        return sorted(str(o) for o in self.g.objects(s if isinstance(s, URIRef) else A(s), A(p)))

    def objs(self, s, p) -> list[URIRef]:
        return sorted(o for o in self.g.objects(s if isinstance(s, URIRef) else A(s), A(p))
                      if isinstance(o, URIRef))

    def typed(self, cls: str) -> list[URIRef]:
        return sorted(s for s in self.g.subjects(RDF.type, A(cls)) if isinstance(s, URIRef))

    def ranked(self, items) -> list:
        return sorted(items, key=lambda x: (self.num(x, "rang", 1e9), str(x)))

    def supers(self, c) -> list[URIRef]:
        return [x for x in self.g.objects(c, RDFS.subClassOf) if isinstance(x, URIRef)]

    def isa(self, x, cls: str) -> bool:
        return (x, RDF.type, A(cls)) in self.g

    def pval(self, s, p):
        """Valeur du paramètre (probabilité) lié à une fiche par une relation."""
        x = self.g.value(s, A(p))
        return self.num(x, "valeur") if x is not None else None

    def only(self, cls, prop: str) -> list[URIRef]:
        """Membres de la restriction « seulement parmi » portée par une classe,
        dans l'ordre où l'ontologie les liste."""
        g = self.g
        for r in g.objects(cls, RDFS.subClassOf):
            if not isinstance(r, BNode) or g.value(r, OWL.onProperty) != A(prop):
                continue
            filler = g.value(r, OWL.allValuesFrom)
            for how in (OWL.oneOf, OWL.unionOf):
                head = g.value(filler, how) if filler is not None else None
                if head is not None:
                    return [x for x in Collection(g, head) if isinstance(x, URIRef)]
        return []

    def card(self, cls: str, prop: str, how, default: int) -> int:
        g = self.g
        for r in g.objects(A(cls), RDFS.subClassOf):
            if isinstance(r, BNode) and g.value(r, OWL.onProperty) == A(prop) \
                    and g.value(r, how) is not None:
                return int(g.value(r, how))
        return default

    def words(self, local: str) -> list[str]:
        """Valeurs d'une liste (lexique ou registre), triées : tirage reproductible."""
        if local not in self._words:
            self._words[local] = (self.vals(local, "contientExpression")
                                  or self.vals(local, "valeurDuRegistre"))
        return self._words[local]

    def span(self, local: str) -> list[float]:
        """Valeurs d'une plage numérique : la liste admise si elle est écrite en
        entier, sinon min → max par pas."""
        if local not in self._span:
            adm, n = self.val(local, "valeursAdmises"), self.num(local, "nombreDeValeurs")
            out = None
            if adm:
                try:
                    out = [float(x) for x in adm.split(",")]
                except ValueError:
                    out = None
                if out is not None and n is not None and len(out) != int(n):
                    out = None
            if out is None:
                lo, hi = self.num(local, "valeurMin"), self.num(local, "valeurMax")
                step = self.num(local, "pas", 1.0) or 1.0
                out = [lo + i * step for i in range(int(round((hi - lo) / step)) + 1)]
            self._span[local] = out
        return self._span[local]

    def weighted(self, s) -> list[tuple[str, float, str]]:
        """« valeur|fréquence[|restriction] » → (valeur, fréquence, restriction)."""
        out = []
        for t in self.vals(s, "valeurPonderee"):
            parts = t.split("|")
            out.append((parts[0], float(parts[1]), parts[2] if len(parts) > 2 else ""))
        return out

    def slots(self, s) -> dict[str, str]:
        return dict(x.split("=", 1) for x in self.vals(s, "emplacementNomme"))

    # prononciation : tables, manières de lire, conditions formelles
    def _speech(self):
        g = self.g
        self.table = {}
        for t in self.typed("TableDePrononciation"):
            d = {}
            for e in self.vals(t, "entree"):
                k, _, v = e.partition(" → ")
                d[k.strip()] = [w.strip() for w in v.split("|")]
            self.table[loc(t)] = d
        self.how = {m: {"chars": self.flag(m, "parCaractere"), "norm": self.val(m, "normalisation"),
                        "tables": [loc(x) for x in self.objs(m, "utiliseTable")]}
                    for m in self.typed("ManiereDeLire")}
        self.fcond = {}
        for c in self.typed("ConditionFormelle"):
            part = g.value(c, A("porteSur"))
            d = {"part": self.val(part, "nomTechnique") if part is not None else None,
                 "mod": self.num(c, "modulo"), "op": None, "value": None}
            for op in NUMERIC_OPS:
                if self.num(c, op) is not None:
                    d["op"], d["value"] = op, self.num(c, op)
            if self.val(c, "parmi"):
                d["op"], d["value"] = "parmi", {float(x) for x in self.val(c, "parmi").split(",")}
            if self.val(c, "presente"):
                d["op"], d["value"] = "presente", self.flag(c, "presente")
            if self.val(c, "conformeA"):
                d["op"], d["value"] = "conformeA", self.val(c, "conformeA")
            self.fcond[c] = d

    def _segment(self, s) -> dict:
        g = self.g
        part, as_kind = g.value(s, A("lit")), g.value(s, A("seDitComme"))
        return {"words": self.vals(s, "motFixe"), "how": self.objs(s, "maniere"),
                "part": self.val(part, "nomTechnique") if part is not None else None,
                "as": self.val(as_kind, "nomTechnique") if as_kind is not None else None,
                "mul": self.num(s, "multipliePar"), "mod": self.num(s, "modulo"),
                "div": self.num(s, "divisePar"), "pad": self.num(s, "surNChiffres"),
                "trim0": self.flag(s, "sansZerosFinaux"),
                "when": [self.fcond[c] for c in self.objs(s, "seulementSi")],
                "skip": self.vals(s, "omisSiSuiviDe")}

    # types de valeur : plages, composantes, variantes, façons de dire
    def _kinds(self):
        g = self.g
        self.kind = {}
        for k in self.typed("TypeDeValeur") + [A("SuffixeDIndicatif"), A("PrefixeDIndicatif")]:
            name = self.val(k, "nomTechnique") or loc(k)
            pl = [loc(p) for p in self.objs(k, "aPourPlage")]
            comps = {}
            for cmp in self.ranked(g.subjects(A("composanteDe"), k)):
                comps[self.val(cmp, "nomTechnique")] = {
                    "lists": [loc(x) for x in self.objs(cmp, "aPourPlage")],
                    "pad": self.num(cmp, "ecritSur"), "repeat": self.num(cmp, "repete"),
                    "max": self.num(cmp, "borneMax"), "lower": self.flag(cmp, "enMinuscules"),
                    "presence": self.num(cmp, "frequenceDePresence"),
                    "add_to": self.name_of(g.value(cmp, A("ajouteA"))),
                    "key_of": self.name_of(g.value(cmp, A("cleDuRegistreDe")))}
            self.kind[name] = {
                "iri": k, "name": name, "comps": comps,
                "num": [p for p in pl if self.isa(A(p), "PlageNumerique")],
                "lists": [p for p in pl if not self.isa(A(p), "PlageNumerique")],
                "template": self.val(k, "gabaritCanonique"),
                "variants": [{"iri": v, "tpl": self.val(v, "gabaritCanonique", ""),
                              "w": self.num(v, "poids", 1.0)}
                             for v in self.ranked(g.subjects(A("varianteDe"), k))],
                "source": loc(g.value(k, A("sourceDeTirage"))), "col": self.num(k, "colonne"),
                "lower": self.flag(k, "enMinuscules"), "pattern": self.val(k, "conformeA"),
                "decimals": self.num(k, "nombreDeDecimales"),
                "per_level": self.num(k, "parNiveauDeVol") or 1,
                "excluded": {w for l in self.objs(k, "exclutLesValeursDe") for w in self.words(loc(l))},
                "unique": self.flag(k, "jamaisDeuxFoisDansUnEchange"),
                "once": self.flag(k, "uneSeuleParTransmission"),
                "swap": self.name_of(g.value(k, A("remplaceParfoisPar"))),
                "how": self.objs(k, "maniere"), "forms": []}
        by_iri = {d["iri"]: d for d in self.kind.values()}
        self.triple = {"p": self.num("forme_triple", "frequence"),
                       "n": int(self.num("forme_triple", "repete", 3)),
                       "word": self.val("forme_triple", "motFixe", "triple"),
                       "kinds": {by_iri[k]["name"] for k in self.objs("forme_triple", "formeDe")
                                 if k in by_iri}}
        for f in self.typed("FormeParlee"):
            if self.num(f, "rangDAspect") is None:
                continue
            form = {"iri": f, "p": self.num(f, "frequence"),
                    "aspect": self.num(f, "rangDAspect"), "order": self.num(f, "rangDeChoix", 0),
                    "conds": [self.fcond[c] for c in self.objs(f, "seulementSi")],
                    "variants": set(self.objs(f, "pourVariante")),
                    "segs": [self._segment(s) for s in self.ranked(g.objects(f, A("aPourMorceau")))]}
            for k in self.objs(f, "formeDe"):
                if k in by_iri:
                    by_iri[k]["forms"].append(form)
        for d in self.kind.values():        # aspects dans l'ordre de la phrase, formes dans l'ordre du tirage
            ranks = sorted({f["aspect"] for f in d["forms"]})
            d["aspects"] = [sorted((f for f in d["forms"] if f["aspect"] == r),
                                   key=lambda f: f["order"]) for r in ranks]

    # commandes, groupes, formulations, conditions
    def _commands(self):
        g = self.g
        bad_props = [A("incompatibleAvec")] + list(
            g.subjects(RDFS.subPropertyOf, A("incompatibleAvec")))
        self.group = {}
        for gr in self.typed("GroupeDeCommandes"):
            self.group[gr] = {"rank": self.num(gr, "rangElocution", 0.0),
                              "sets": {loc(x) for x in self.supers(gr)
                                       if self.isa(x, "EnsembleDeRegle")},
                              "bad": set(g.objects(gr, A("groupeIncompatibleAvec")))}
        self.form, self.cmd = {}, {}
        for c in self.typed("TypeDeCommande"):
            sup = self.supers(c)
            d = {"iri": c, "name": self.val(c, "nomTechnique"),
                 "label": str(g.value(c, RDFS.label) or ""),
                 "w": self.num(c, "poidsDeTirage", 1.0),
                 "group": next((x for x in sup if self.isa(x, "GroupeDeCommandes")), None),
                 "sets": {loc(x) for x in sup if self.isa(x, "EnsembleDeRegle")},
                 "fc": self.only(c, "formuleePar"), "fp": self.only(c, "collationneePar"),
                 "conds": self.only(c, "porteCondition"),
                 "bad": {o for p in bad_props for o in g.objects(c, p)},
                 "sens": loc(g.value(c, A("sensVertical"))),
                 "swap_p": self.num(c, "frequenceDeBalise"),
                 "swap_mix": [tuple(x.strip() for x in e.split(" → ")) for e in self.vals(
                     g.value(c, A("profilDeBalises")), "entree")]
                 if g.value(c, A("profilDeBalises")) is not None else [],
                 "phases": {loc(x)[len("phase_"):] for x in g.objects(c, A("autoriseeEnPhase"))}}
            for f in d["fc"] + d["fp"]:
                self._form(f)
            self.cmd[c] = d
        for c, d in list(self.cmd.items()):       # l'incompatibilité vaut dans les deux sens
            for other in d["bad"]:
                if other in self.cmd:
                    self.cmd[other]["bad"].add(c)
        self.by_name = {d["name"]: c for c, d in self.cmd.items()}
        self.cond = {c: {"iri": c, "text": self.val(c, "gabarit", ""),
                         "w": self.num(c, "poids", 1.0), "slots": self.slots(c),
                         "ban": set(g.objects(c, A("interditeAvecGroupe"))),
                         "conn": self.val(c, "connecteur", "")}
                     for c in self.typed("Condition")}

    def _form(self, f):
        if f not in self.form:
            self.form[f] = {"iri": f, "text": self.val(f, "texte", ""), "slots": self.slots(f),
                            "code": self.val(f, "construiteParLeCode") is not None,
                            "p": self.num(f, "frequence")}
        return self.form[f]

    # règles de composition et de cohérence des valeurs
    def _rules(self):
        g = self.g
        t = A("TransmissionControleur")
        self.extra_slots = int(self.num(t, "emplacementsSupplementaires", 0))
        self.extra_p = self.num(t, "probabiliteEmplacement", 0.0)
        self.affinities = []
        for r in sorted(g.subjects(A("ajouteCommande"), None)):
            self.affinities.append({"trigger": loc(g.value(r, A("declenchePar"))),
                                    "add": g.value(r, A("ajouteCommande")),
                                    "unless": g.value(r, A("saufSiGroupe")),
                                    "p": self.num(r, "frequence", 0.0)})
        self.rank_rules = sorted(
            ({"effect": self.val(r, "effetSurLeRang"), "order": self.num(r, "rangDeChoix", 0),
              "target": loc(g.value(r, A("cibleDuRang"))),
              "trigger": loc(g.value(r, A("declenchePar"))),
              "value": self.pval(r, "utiliseParametre") if g.value(r, A("utiliseParametre"))
              is not None else self.num(r, "valeur", 0.0)}
             for r in set(g.subjects(A("effetSurLeRang"), None))), key=lambda x: x["order"])
        self.shared = {self.val(k, "nomTechnique"): loc(g.value(r, A("saufPour")))
                       for r, k in g.subject_objects(A("partageLaValeur"))}
        self.caps = [({self.val(k, "nomTechnique") for k in self.objs(r, "plafonne")},
                      loc(g.value(r, A("declenchePar"))), self.num(r, "valeur"))
                     for r in sorted(set(g.subjects(A("plafonne"), None)))]
        self.cross_groups = set(g.objects(None, A("borneLeGroupe")))
        self.set_mix = {loc(e): self.weighted(e) for e in self.typed("EnsembleDeRegle")
                        if self.weighted(e)}

    def _errors(self):
        g = self.g
        self.error = {}
        for e in self.typed("ErreurDeValeur"):
            k = g.value(e, A("valeurConcernee"))
            if k is not None:
                part = g.value(e, A("porteSur"))
                self.error[self.val(k, "nomTechnique")] = {
                    "gap": self.num(e, "ecart"), "mod": self.num(e, "modulo"),
                    "part": self.val(part, "nomTechnique") if part is not None else None,
                    "sixty": self.flag(e, "baseSoixante")}
        self.confusions = defaultdict(list)
        for t in ("ConfusionDeCommande", "ConfusionDUnite", "ConfusionDeFormulation"):
            for x in self.typed(t):
                forms = [self._form(f) for f in self.objs(x, "formulationErronee")]
                self.confusions[g.value(x, A("commandeDonnee"))].append({
                    "type": t, "w": self.num(x, "poidsPlausibilite", 1.0), "forms": forms,
                    "read": g.value(x, A("commandeRelue")),
                    "rx": self.val(x, "expressionReguliere"), "to": self.val(x, "remplacement"),
                    "mul": self.num(x, "multipliePar"), "div": self.num(x, "divisePar"),
                    "max": self.num(x, "auPlus"), "min": self.num(x, "auMoins"),
                    "multiple": self.num(x, "multipleDe"),
                    "as": self.name_of(g.value(x, A("seDitComme")))})

    # éléments, ordres et retouches d'un tour de parole
    def _turn(self):
        g = self.g
        self.elem = {}
        for e in set(g.subjects(RDFS.subClassOf, A("ElementDeTour"))) \
                | set(g.subjects(RDFS.subClassOf, A("DeclarationDUrgence"))):
            self.elem[loc(e)] = {"C": self.num(e, "frequenceControleur", 0.0),
                                 "P": self.num(e, "frequencePilote", 0.0),
                                 "lists": [loc(x) for x in self.objs(e, "aPourPlage")]}
        self.fill_from = {loc(s): loc(o) for s, o in g.subject_objects(A("emplacementRempliPar"))}
        self.cs_len = (self.card("SuffixeDIndicatif", "contientElementDIndicatif",
                                 OWL.minQualifiedCardinality, 3),
                       self.card("SuffixeDIndicatif", "contientElementDIndicatif",
                                 OWL.maxQualifiedCardinality, 5))
        # longueurs du suffixe pondérées (« longueur|fréquence ») ; sinon uniforme
        self.cs_len_w = sorted(
            (int(a), float(b)) for a, b, *_ in
            (str(x).split("|") for x in g.objects(A("SuffixeDIndicatif"), A("valeurPonderee"))))
        # élément -> élément sans lequel il n'est pas dit (« it's » -> nom de station)
        self.requires = {loc(s_): loc(o_) for s_, o_ in g.subject_objects(A("exigeLaPresenceDe"))}
        self.cs_digit_p = self.num("ChiffreDIndicatif", "frequence", 0.7)
        self.acks = set(self.words("lex_BARE_ACKS"))
        side = {A("cote_controleur"): "C", A("cote_pilote"): "P"}
        self.orders = []
        for o in self.ranked(self.typed("OrdreDeTour")):
            self.orders.append({
                "side": side.get(g.value(o, A("cote"))), "emergency": self.flag(o, "enCasDUrgence"),
                "draws": [self.val(p, "nomTechnique") for p in self.objs(o, "siTirage")],
                "need": [loc(x) for x in self.objs(o, "siPresent")],
                "positions": [(loc(g.value(p, A("place"))), self.val(p, "restriction"))
                              for p in self.ranked(g.objects(o, A("aPourPosition")))]})
        # éléments qui se glissent dans un tour ordonné : la règle est sur leur fiche
        self.retouches = []
        for e in sorted(g.subjects(A("modeDInsertion"), None),
                        key=lambda x: self.num(x, "rangDInsertion", 0)):
            mode = self.val(e, "modeDInsertion")
            self.retouches.append({
                "type": "liaison" if mode == "liaison" else "insertion", "insert": loc(e),
                "scope": {loc(x) for x in self.objs(e, "seGlisseParmi")}, "place": mode,
                "p": self.pval(e, "utiliseParametre"),
                "not_emergency": self.flag(e, "saufOrdreDUrgence"),
                "except": self.val(e, "saufRestriction")})
        # habitudes de prononciation d'un locuteur (« niner ») : valent pour tout son tour
        for h in self.typed("HabitudeDePrononciation"):
            self.retouches.append({"type": "substitution", "p": self.pval(h, "utiliseParametre"),
                                   "from": self.val(h, "motRemplace"),
                                   "to": self.val(h, "remplacement")})

    # précisions greffées, auto-correction, urgences
    def _extras(self):
        g = self.g
        self.greffes = []
        for x in self.ranked(self.typed("PrecisionGreffee")):
            self.greffes.append({
                "key": loc(x), "cmds": set(self.objs(x, "greffeeA")),
                "texts": self.vals(x, "texteGreffe"), "place": self.val(x, "placeDeLaGreffe", ""),
                "word": self.val(x, "motRepere"), "p": self.pval(x, "utiliseParametre"),
                "unless_said": self.vals(x, "saufSiDejaDit"),
                "with_value": self.flag(x, "seulementAvecValeur"),
                "unless_group": g.value(x, A("saufSiGroupe")),
                "reread": self.pval(x, "frequenceDeRelecture"),
                "same": self.flag(x, "relectureIdentique"), "both": self.flag(x, "desDeuxCotes"),
                "slots": self.slots(x), "sens": loc(g.value(x, A("motSelonLeSens"))),
                "tails": self.weighted(x)})
        ac = A("auto_correction")
        self.autocorrect = {"p": self.pval(ac, "utiliseParametre") or 0.0,
                            "cmds": set(self.objs(ac, "corrigeLesCommandes")),
                            "words": self.weighted(ac)}
        self.emergencies = [{"key": loc(s), "p": self.pval(s, "utiliseParametre") or 0.0,
                             "keyword": self.val(s, "motCle", ""),
                             "word": self.val(s, "motDIndicatif", ""),
                             "failures": loc(g.value(s, A("pannesPossibles"))),
                             "follow": self.pval(s, "frequenceDeLaSuite") or 0.0,
                             "pilot_share": self.pval(s, "partDuPilote") or 0.0}
                            for s in self.ranked(self.typed("SituationDUrgence"))]
        self.fills = [{"rx": self.val(f, "motif"), "to": self.vals(f, "gabaritDeRemplacement"),
                       "slots": self.slots(f)}
                      for f in self.ranked(self.typed("RemplissageDUrgence"))]

    # géographie : distributions et registres de chaque région
    def _geography(self):
        g = self.g
        self.regions = {loc(r)[len("region_"):]: str(g.value(r, RDFS.label))
                        for r in self.typed("Region")}
        self.dist = {}
        for d in self.typed("Distribution"):
            key = (loc(g.value(d, A("distributionDe"))),
                   loc(g.value(d, A("pourRegion")))[len("region_"):])
            pts = [p.rsplit("|", 1) for p in self.vals(d, "point")]
            self.dist[key] = ([v for v, _ in pts], [float(w) for _, w in pts])
        self.regional = {}
        for r in self.typed("RegistreRegional"):
            key = (loc(g.value(r, A("tientLieuDe"))), loc(g.value(r, A("pourRegion")))[len("region_"):])
            self.regional[key] = [x for x in self.val(r, "valeursDeLaRegion", "").split(" | ") if x]


# ── Interprète ───────────────────────────────────────────────────────────────
class Generator:
    force_error: str | None = None           # "value" | "command"
    force_emergency: str | None = None       # identifiant d'une situation d'urgence

    def __init__(self, onto: Ontology, seed: int | None = None, region: str = "UNIFORME",
                 phase: str | None = None):
        o = self.o = onto
        self.r = random.Random(seed)
        if region not in o.regions:
            raise SystemExit(f"Région inconnue : {region}. Régions : {', '.join(sorted(o.regions))}")
        self.region = region
        self.pool = [c for c, d in o.cmd.items()
                     if d["fc"] and (phase is None or phase in d["phases"])]
        if not self.pool:
            raise SystemExit(f"Aucune commande pour la phase « {phase} ».")
        self._lines: dict = {}
        self._rx: dict = {}
        self._mix = None

    # tirages
    def pick(self, seq):
        return seq[self.r.randrange(len(seq))]

    def wpick(self, items, weights):
        return self.r.choices(items, weights=weights)[0]

    def chance(self, p) -> bool:
        return bool(p) and self.r.random() < p

    def P(self, name: str) -> float:
        return self.o.param.get(name) or 0.0

    def exclusive(self, weighted):
        """Tirage unique sur des fréquences cumulées : (valeur, fréquence)… ; None
        si le tirage tombe au-delà (« le reste du temps »)."""
        r, acc = self.r.random(), 0.0
        for value, p in weighted:
            acc += p
            if r < acc:
                return value
        return None

    # géographie : un registre est celui de la région quand elle en a un
    def reg(self, local: str) -> list[str]:
        return self.o.regional.get((local, self.region)) or self.o.words(local)

    def lines(self, local: str) -> list[list[str]]:
        key = (local, self.region)
        if key not in self._lines:
            self._lines[key] = [x.split(SEP) for x in self.reg(local)]
        return self._lines[key]

    def from_region(self, target: str) -> str | None:
        """Valeur tirée dans la distribution de la région (None : la région ne dit
        rien, ou renvoie au reste du domaine)."""
        if self.region == "UNIFORME" or (target, self.region) not in self.o.dist:
            return None
        v = self.wpick(*self.o.dist[(target, self.region)])
        return None if v.startswith("autres") else v

    # ── assembler une valeur ────────────────────────────────────────────────
    def number(self, k, lo=None, hi=None) -> str:
        """Valeur d'une plage numérique ; `lo` / `hi` en niveaux de vol (pieds ÷ 100)."""
        div, dec = k["per_level"], k["decimals"]

        def ok(v):
            return (lo is None or v / div >= lo) and (hi is None or v / div <= hi)

        def fmt(v):
            return f"{v:.{int(dec)}f}" if dec else str(int(round(v)))
        key = (loc(k["iri"]), self.region)
        if self.region != "UNIFORME" and key in self.o.dist:
            vals, w = self.o.dist[key]
            keep = [(v, x) for v, x in zip(vals, w) if not v.startswith("autres") and ok(float(v))]
            if keep:
                return fmt(float(self.wpick([v for v, _ in keep], [x for _, x in keep])))
        span = self.o.span(k["num"][0])
        keep = [v for v in span if ok(v)]
        if not keep:      # intervalle hors domaine : la valeur la plus proche de la borne
            edge = hi if hi is not None else lo
            keep = [min(span, key=lambda v: abs(v / div - edge))]
        return fmt(self.pick(keep))

    def bounds(self, name, c, st):
        """Plafond en approche et niveau de croisement (règles lues dans l'ontologie)."""
        lo, hi = None, st.get("cap", {}).get(name)
        if c and self.o.cmd[c]["group"] in self.o.cross_groups and st.get("vert"):
            sens, target = st["vert"]
            if sens == "sens_montee":
                lo = target
            else:
                hi = target if hi is None else min(hi, target)
        return lo, hi

    def draw(self, name: str, c=None, st: dict | None = None, line=None) -> Val:
        st = st if st is not None else {}
        k = self.o.kind.get(name)
        if k is None:
            return Val(name, "")
        d = self.o.cmd.get(c) if c else None
        if k["swap"] and d and self.chance(d["swap_p"]):     # un point remplacé par une balise
            self._mix = [(t, float(w), "") for t, w in d["swap_mix"]]
            v = self.draw(k["swap"], c, st)
            self._mix = None
            v.said = self.say(v)
            return v
        if name in self.o.shared:                 # une même valeur pour toute la transmission
            crossing = c is not None and self.o.shared[name] in self.o.cmd[c]["sets"]
            if not crossing:
                if ("shared", name) not in st:
                    st[("shared", name)] = self.fresh(k, c, st, line)
                return st[("shared", name)]
            for _ in range(20):                   # la commande exceptée en désigne une autre
                v = self.fresh(k, c, st, line)
                if ("shared", name) not in st or v.canon != st[("shared", name)].canon:
                    break
            return v
        v = self.fresh(k, c, st, line)
        if k["unique"]:
            used = st.setdefault(("used", name), set())
            for _ in range(20):
                if v.canon not in used:
                    break
                v = self.fresh(k, c, st, line)
            used.add(v.canon)
        if k["once"]:
            st[("once", name)] = True
        return v

    def fresh(self, k, c, st, line=None) -> Val:
        for _ in range(50):
            v = self.raw(k, c, st, line)
            if v.canon not in k["excluded"] and \
                    (not k["pattern"] or re.fullmatch(k["pattern"], v.canon)) and self.valid(k, v):
                return v
            line = None
        return v

    def raw(self, k, c, st, line) -> Val:
        name = k["name"]
        if k["source"]:                           # une ligne de registre, ou la région
            canon = self.from_region(loc(k["iri"])) if line is None else None
            if canon is None:
                cols = line or self.pick(self.lines(k["source"]))
                canon = cols[-1] if k["col"] == 2 else cols[0]
            if k["lower"]:
                canon = canon.lower()
            return self.parse(k, canon) or Val(name, canon)
        if k["comps"]:
            canon = self.from_region(loc(k["iri"]))
            v = self.parse(k, canon) if canon else None
            return v or self.compose(k, c)
        if k["num"]:
            lo, hi = self.bounds(name, c, st)
            canon = self.number(k, lo, hi)
            sens = self.o.cmd[c]["sens"] if c else ""
            if name in st.get("cap_kinds", ()) and sens in ("sens_montee", "sens_descente"):
                st["vert"] = (sens, int(canon) // int(k["per_level"]))
            return Val(name, canon)
        pool = [w for l in k["lists"] for w in self.reg(l)]
        return Val(name, self.pick(pool) if pool else "")

    def compose(self, k, c) -> Val:
        var = self.wpick(k["variants"], [v["w"] for v in k["variants"]]) if k["variants"] else None
        tpl = var["tpl"] if var else k["template"] or ""
        comps = {}
        for opt, name, _text in TOKEN.findall(tpl):
            for cn in ([name] if name else SLOT.findall(opt)):
                cd = k["comps"].get(cn)
                if cd is None or (opt and cd["presence"] is not None
                                  and not self.chance(cd["presence"])):
                    continue
                comps[cn] = self.component(k, cn, cd, comps, c)
        return Val(k["name"], self.render(tpl, k, comps), comps, var["iri"] if var else None)

    def component(self, k, cn, cd, comps, c) -> str:
        lists = cd["lists"]
        nums = [l for l in lists if self.o.isa(A(l), "PlageNumerique")]
        if nums:
            span = [v for v in self.o.span(nums[0]) if cd["max"] is None or v <= cd["max"]]
            n = int(cd["repeat"] or 1)
            if n > 1:
                return "".join(str(int(self.pick(span))) for _ in range(n))
            v = self.pick(span)
            if cd["add_to"]:
                v += float(comps[cd["add_to"]])
            return str(int(round(v))).zfill(int(cd["pad"] or 0))
        lst = lists[0]
        if len(lists) > 1:                        # plusieurs registres : au prorata, ou selon la commande
            keys = {l: self.o.val(l, "cleDeType") for l in lists}
            mix = self._mix or (next((self.o.set_mix[s] for s in sorted(self.o.cmd[c]["sets"])
                                      if s in self.o.set_mix), None) if c else None)
            usable = [l for l in lists if self.reg(l)]
            w = {l: len(self.reg(l)) for l in usable}
            if mix:
                by_key = {t: p for t, p, _ in mix}
                picked = {l: by_key[keys[l]] for l in usable if keys[l] in by_key}
                w = picked or w
            lst = self.wpick(list(w), list(w.values()))
            for other, od in k["comps"].items():
                if od["key_of"] == cn:
                    comps[other] = keys[lst] or ""
        v = self.pick(self.reg(lst))
        v = "" if v.startswith("(") else v
        return v.lower() if cd["lower"] else v

    def render(self, tpl: str, k, comps: dict) -> str:
        out = []
        for opt, name, text in TOKEN.findall(tpl):
            if name:
                out.append(comps.get(name, ""))
            elif opt:
                if all(n in comps for n in SLOT.findall(opt)):
                    out.append(SLOT.sub(lambda m: comps[m[1]], opt))
            else:
                out.append(text)
        return "".join(out)

    def pattern(self, k, tpl: str):
        """Expression qui redécoupe une écriture en composantes, tirée du gabarit."""
        key = (k["name"], tpl)
        if key not in self._rx:
            def group(name):
                cd = k["comps"].get(name, {"lists": [], "pad": None, "repeat": None})
                nums = [l for l in cd["lists"] if self.o.isa(A(l), "PlageNumerique")]
                if nums:
                    n = cd["repeat"] or cd["pad"]
                    body = rf"\d{{{int(n)}}}" if n else r"\d+"
                elif len(cd["lists"]) == 1 and len(self.o.words(cd["lists"][0])) <= 60:
                    words = sorted(self.o.words(cd["lists"][0]), key=len, reverse=True)
                    body = "|".join(re.escape(w) for w in words if not w.startswith("("))
                    if any(w.startswith("(") for w in words):
                        body = f"(?:{body})?"
                else:
                    body = ".+?"
                return f"(?P<{name}>{body})"
            parts = []
            for opt, name, text in TOKEN.findall(tpl):
                if name:
                    parts.append(group(name))
                elif opt:
                    parts.append("(?:" + "".join(
                        group(n) if n else re.escape(t)
                        for _o, n, t in TOKEN.findall(opt)) + ")?")
                else:
                    parts.append(re.escape(text))
            self._rx[key] = re.compile("".join(parts))
        return self._rx[key]

    def parse(self, k, canon: str) -> Val | None:
        """Composantes d'une écriture (valeur venue d'une région, d'un registre, d'une erreur)."""
        if not k["comps"]:
            return Val(k["name"], canon)
        for var in k["variants"] or [None]:
            tpl = var["tpl"] if var else k["template"]
            m = self.pattern(k, tpl).fullmatch(canon) if tpl else None
            if m:
                comps = {n: v for n, v in m.groupdict().items() if v is not None}
                return Val(k["name"], canon, comps, var["iri"] if var else None)
        return None

    def valid(self, k, v: Val) -> bool:
        """Chaque composante numérique doit appartenir à sa plage."""
        for cn, x in v.comps.items():
            cd = k["comps"].get(cn)
            nums = [l for l in cd["lists"] if self.o.isa(A(l), "PlageNumerique")] if cd else []
            if nums and not cd["add_to"] and not cd["repeat"] and x != "":
                if float(x) not in self.span_set(nums[0]):
                    return False
        return True

    def span_set(self, local):
        key = ("set", local)
        if key not in self._rx:
            self._rx[key] = set(self.o.span(local))
        return self._rx[key]

    # ── prononcer une valeur ────────────────────────────────────────────────
    def holds(self, c, v: Val) -> bool:
        if c["op"] == "presente":
            return bool(v.comps.get(c["part"])) == c["value"]
        x = v.comps.get(c["part"]) if c["part"] else v.canon
        if x is None:
            return False
        if c["op"] == "conformeA":
            return re.fullmatch(c["value"], str(x)) is not None
        try:
            n = float(x)
        except ValueError:
            return False
        if c["mod"]:
            n %= c["mod"]
        op, x = c["op"], c["value"]
        if op == "parmi":
            return n in x
        if op == "multipleDe":
            return n % x == 0
        return n == x if op == "egalA" else n >= x if op == "auMoins" else n <= x

    def lookup(self, tables, key: str) -> str:
        for t in tables:
            alts = self.o.table.get(t, {}).get(key) or self.o.table.get(t, {}).get(key.upper())
            if alts:
                return self.pick(alts)
        return ""

    def read(self, x: str, how) -> str:
        """Lit un texte selon une manière de lire de l'ontologie."""
        h = self.o.how[how]
        if h["norm"] == "sans accents, minuscules":
            x = fold(x)
        elif h["norm"] == "initiales en capitales":
            x = x.title()
        if not h["tables"]:
            return x
        if h["chars"]:
            return " ".join(w for w in (self.lookup(h["tables"], ch) for ch in x) if w)
        return self.lookup(h["tables"], str(int(x)) if x.isdigit() else x)

    def piece(self, s, v: Val, after: str) -> str:
        """Un morceau d'une façon de dire."""
        if not all(self.holds(c, v) for c in s["when"]):
            return ""
        if s["words"]:
            if any(after.lstrip().startswith(t) for t in s["skip"]):
                return ""
            return self.pick(s["words"])
        x = v.comps.get(s["part"]) if s["part"] else v.canon
        if x is None or x == "":
            return ""
        if s["mul"] or s["mod"] or s["div"]:
            n = float(x)
            if s["mul"]:
                n = round(n * s["mul"])
            if s["mod"]:
                n %= s["mod"]
            if s["div"]:
                n //= s["div"]
            x = str(int(round(n)))
        if s["pad"]:
            x = x.zfill(int(s["pad"]))
        if s["trim0"]:
            x = x.rstrip("0") or x[:1]
        if s["as"]:
            return self.say(Val(s["as"], x))
        return self.read(x, self.pick(s["how"])) if s["how"] else x

    def say(self, v: Val, after: str = "") -> str:
        """Met une valeur en mots : pour chaque aspect, une forme (tirage unique,
        fréquences cumulées dans l'ordre du tirage), puis ses morceaux."""
        k = self.o.kind.get(v.kind)
        if v.said is not None:
            return v.said
        if not k or not k["aspects"]:
            return v.canon
        out = []
        for forms in k["aspects"]:
            r, acc = self.r.random(), 0.0
            for f in forms:
                if (f["variants"] and v.var not in f["variants"]) or \
                        not all(self.holds(c, v) for c in f["conds"]):
                    continue
                acc += f["p"] or 0.0
                if f["p"] is None or r < acc:
                    out += [self.piece(s, v, after) for s in f["segs"]]
                    break
        s = " ".join(x for x in out if x)
        return self.repeat(s) if v.kind in self.o.triple["kinds"] else s

    def repeat(self, spoken: str) -> str:
        """Mots identiques à la suite → « triple X » (fiche de la répétition)."""
        t = self.o.triple
        w, out, i = spoken.split(), [], 0
        while i < len(w):
            j = i
            while j < len(w) and w[j] == w[i]:
                j += 1
            if j - i == t["n"] and self.chance(t["p"]):
                out += [t["word"], w[i]]
            else:
                out += w[i:j]
            i = j
        return " ".join(out)

    # ── indicatif ───────────────────────────────────────────────────────────
    def callsign(self) -> tuple[str, str]:
        o = self.o
        pre, suf = o.kind["PrefixeDIndicatif"], o.kind["SuffixeDIndicatif"]
        line = self.from_region("PrefixeDIndicatif")
        cols = line.split(SEP) if line else self.pick(self.lines(pre["source"]))
        digits, letters = sorted(o.table["table_chiffres"]), sorted(o.table["table_alphabet"])
        code = "".join(self.pick(digits) if self.r.random() < o.cs_digit_p else self.pick(letters)
                       for _ in range(self.cs_length()))
        name = self.read(cols[0], self.pick(pre["how"])) if pre["how"] else cols[0]
        return f"{name} {self.say(Val(suf['name'], code))}", cols[-1] + code

    def cs_length(self) -> int:
        o = self.o
        if o.cs_len_w:
            return self.r.choices([k for k, _ in o.cs_len_w], [w for _, w in o.cs_len_w])[0]
        return self.r.randint(*o.cs_len)

    # ── chaîne de commandes ─────────────────────────────────────────────────
    def compatible(self, c, chain) -> bool:
        d = self.o.cmd[c]
        return (c not in chain and not (d["bad"] & set(chain))
                and all(self.o.cmd[x]["group"] != d["group"] for x in chain))

    def chain(self, seed) -> list:
        o, chain = self.o, [seed]
        for _ in range(o.extra_slots):
            if self.r.random() >= o.extra_p:
                continue
            cands = [c for c in self.pool if self.compatible(c, chain)]
            if not cands:
                break
            chain.append(self.wpick(cands, [o.cmd[c]["w"] for c in cands]))
        for a in o.affinities:
            if (a["add"] in self.pool and self.compatible(a["add"], chain)
                    and a["unless"] not in {o.cmd[c]["group"] for c in chain}
                    and any(a["trigger"] in o.cmd[c]["sets"] for c in chain)
                    and self.r.random() < a["p"]):
                chain.append(a["add"])
        present = {s for c in chain for s in o.cmd[c]["sets"]}

        def rank(c):
            """Rang d'élocution du groupe, modifié par la première règle de rang qui s'applique."""
            grp = o.cmd[c]["group"]
            gd = o.group[grp]
            for rule in o.rank_rules:
                if (rule["trigger"] and rule["trigger"] not in present) or \
                        rule["target"] not in gd["sets"] | {loc(grp)}:
                    continue
                if rule["effect"] == "décale":
                    return gd["rank"] + rule["value"]
                if rule["effect"] == "fixe":
                    return rule["value"]
                return gd["rank"] + self.r.uniform(-rule["value"], rule["value"])
            return gd["rank"]
        return [c for _, _, c in sorted((rank(c), i, c) for i, c in enumerate(chain))]

    # ── une commande : formulation, valeurs, collationnement ────────────────
    def atco_form(self, d) -> dict:
        forms = [self.o.form[f] for f in d["fc"]]
        for f in forms:                    # formulation assemblée, à fréquence propre
            if f["code"] and f["p"] is not None and self.r.random() < f["p"]:
                return f
        plain = [f for f in forms if not (f["code"] and f["p"] is not None)]
        return self.pick(plain or forms)

    def values(self, text: str, slots: dict, c, st) -> dict:
        """Une valeur par emplacement. Les emplacements dont le type se tire dans un
        même registre partagent la même ligne (une station et SA fréquence)."""
        vals, shared_line = {}, {}
        names = list(dict.fromkeys(SLOT.findall(text)))
        by_source = defaultdict(list)
        for ph in names:
            k = self.o.kind.get(slots.get(ph, ""))
            if k and k["source"]:
                by_source[k["source"]].append(k)
        for src, kinds in by_source.items():
            if len(kinds) > 1:
                for _ in range(50):
                    line = self.pick(self.lines(src))
                    if all(self.checked(k, line) for k in kinds):
                        break
                shared_line[src] = line
        for ph in names:
            name = slots.get(ph, "")
            k = self.o.kind.get(name)
            vals[ph] = self.draw(name, c, st, shared_line.get(k["source"]) if k else None)
        return vals

    def checked(self, k, line) -> bool:
        canon = line[-1] if k["col"] == 2 else line[0]
        v = self.parse(k, canon)
        return v is not None and self.valid(k, v)

    def fill(self, text: str, vals: dict) -> str:
        s = SLOT.sub(lambda m: self.say(vals[m[1]], text[m.end():]) if m[1] in vals else "", text)
        return " ".join(s.split())

    def pilot_form(self, d, fc, vals, n_valued) -> dict | None:
        """Ce que le pilote peut relire (règles de collationnement)."""
        pool = [f for f in (self.o.form[x] for x in d["fp"])
                if set(SLOT.findall(f["text"])) <= set(vals)]
        if vals:                           # les accusés assemblés ne servent qu'au cas sans valeur
            pool = [f for f in pool if not (f["code"] and "{" not in f["text"])]
        bare = [f for f in pool if f["code"] and f["text"].strip() == "{v}"]
        pool = [f for f in pool if f not in bare]
        if bare and n_valued == 1 and "Ens_VALUE_ONLY_READBACK" in d["sets"] \
                and self.chance(self.P("_VALUE_ONLY_PROB")):
            return bare[0]
        if n_valued > 1:
            pool = [f for f in pool if not f["text"].startswith("{")] or pool

        def sense(text, a, b):
            w = set(text.split())
            return a if a in w and b not in w else b if b in w and a not in w else None
        for a, b in (("left", "right"), ("inbound", "outbound")):
            want = sense(fc["text"], a, b)
            pool = ([f for f in pool if sense(f["text"], a, b) in (None, want)]
                    or [f for f in pool if sense(f["text"], a, b) is None] or pool)
        acks = [f for f in pool if f["text"] in self.o.acks]
        full = [f for f in pool if f["text"] not in self.o.acks]
        if acks and full:
            pool = acks if self.chance(self.P("_BARE_ACK_PROB")) else full
        return self.pick(pool) if pool else None

    # ── erreurs de valeur (collationnement, auto-correction) ────────────────
    def perturb(self, v: Val, avoid=()) -> Val | None:
        """Valeur fausse mais plausible, selon la fiche d'erreur du type de valeur."""
        e, k = self.o.error.get(v.kind), self.o.kind.get(v.kind)
        if e is None or k is None:
            return None
        for _ in range(16):
            w = self.wrong(v, e, k)
            if w is not None and w.canon != v.canon and w.canon not in avoid:
                return w
        return None

    def wrong(self, v: Val, e, k) -> Val | None:
        sign = self.pick((-1, 1))
        if e["gap"] is None:
            return self.fresh(k, None, {})
        if e["sixty"]:                            # heures et minutes
            total = (int(v.canon[:2]) * 60 + int(v.canon[2:]) + sign * int(e["gap"])) % 1440
            return self.parse(k, f"{total // 60:02d}{total % 60:02d}")
        if e["part"]:                             # l'erreur porte sur une composante
            cd = k["comps"][e["part"]]
            x = float(v.comps[e["part"]]) + sign * e["gap"]
            if e["mod"]:
                x %= e["mod"]
            else:
                span = self.o.span([l for l in cd["lists"] if self.o.isa(A(l), "PlageNumerique")][0])
                if x < span[0] or x > span[-1]:
                    x = float(v.comps[e["part"]]) - sign * e["gap"]
            comps = {**v.comps, e["part"]: str(int(round(x))).zfill(int(cd["pad"] or 0))}
            tpl = next((t["tpl"] for t in k["variants"] if t["iri"] == v.var), k["template"])
            return Val(v.kind, self.render(tpl, k, comps), comps, v.var)
        span = self.o.span(k["num"][0])
        x = float(v.canon) + sign * e["gap"]
        if e["mod"]:
            x = x % e["mod"] or e["mod"]
        elif x < span[0] - 1e-9 or x > span[-1] + 1e-9:      # au bord : dans l'autre sens
            x = float(v.canon) - sign * e["gap"]
        dec = k["decimals"]
        return Val(v.kind, f"{x:.{int(dec)}f}" if dec else str(int(round(x))))

    def value_error(self, item) -> bool:
        slots = [ph for ph in SLOT.findall(item["fp"]["text"]) if ph in item["vals"]]
        self.r.shuffle(slots)
        for ph in sorted(slots, key=lambda p: p != "v"):
            v = item["vals"][ph]
            w = self.perturb(v, avoid={item.get("corrected")})
            if w is not None:
                item["pilot"] = self.fill(item["fp"]["text"], {**item["vals"], ph: w})
                item["pl"].update(readback_error=True, readback_error_kind="value",
                                  value=w.canon, expected_value=v.canon)
                return True
        return False

    def command_error(self, item) -> bool:
        o, opts = self.o, []
        if item.get("corrected"):
            return False
        for cf in o.confusions.get(item["c"], []):
            if cf["type"] == "ConfusionDeFormulation":
                if item["fp"] and cf["rx"] and re.search(cf["rx"], item["fp"]["text"]):
                    opts.append((cf, None, item["vals"]))
                continue
            vals = item["vals"]
            if cf["type"] == "ConfusionDUnite":       # conversion bornée, écrite sur la fiche
                v = vals.get("v")
                n = float(v.canon) if v is not None and cf["as"] else None
                if n is None or (cf["max"] is not None and n > cf["max"]) \
                        or (cf["min"] is not None and n < cf["min"]) \
                        or (cf["multiple"] and n % cf["multiple"]):
                    continue
                n = n * cf["mul"] if cf["mul"] else n // cf["div"] if cf["div"] else n
                vals = {**vals, "v": Val(cf["as"], int(n))}
            own = {o.form[f]["text"] for f in o.cmd[item["c"]]["fp"]}
            forms = [f for f in cf["forms"] if f["text"] not in own
                     and f["text"] not in o.acks and set(SLOT.findall(f["text"])) <= set(vals)]
            if forms:
                opts.append((cf, forms, vals))
        if not opts:
            return False
        cf, forms, vals = self.wpick(opts, [x[0]["w"] for x in opts])
        if forms is None:
            text, read = re.sub(cf["rx"], cf["to"], item["fp"]["text"]), item["c"]
        else:
            text, read = self.pick(forms)["text"], cf["read"]
        item["pilot"] = self.fill(text, vals)
        item["pl"].update(readback_error=True, readback_error_kind="command",
                          command=o.cmd[read]["name"], expected_command=o.cmd[item["c"]]["name"],
                          formulation=text, confusion=cf["type"])
        return True

    # ── auto-correction et précisions greffées ──────────────────────────────
    def self_correct(self, it) -> None:
        ac = self.o.autocorrect
        v = it["vals"].get("v")
        if it["c"] not in ac["cmds"] or v is None or not self.chance(ac["p"]):
            return
        w = self.perturb(v)
        if w is None:
            return
        word = self.wpick([x[0] for x in ac["words"]], [x[1] for x in ac["words"]])
        bad = self.fill(it["fc"]["text"], {**it["vals"], "v": w})
        it["atco"] = f"{bad} {word} {it['atco']}"
        it["corrected"] = w.canon

    def graft_text(self, gf, it, vals) -> str:
        tpl = self.pick(gf["texts"])
        if "{sens}" in tpl:                       # mot pris dans la table selon le sens de la commande
            t = self.o.table.get(gf["sens"], {})
            word = t.get(self.o.cmd[it["c"]]["sens"]) or t.get("défaut") or [""]
            tpl = tpl.replace("{sens}", word[0])
        text = self.fill(tpl, vals)
        tail = self.exclusive([(t, p) for t, p, _ in gf["tails"]]) if gf["tails"] else None
        return f"{text} {tail}" if tail else text

    def graft(self, it, groups, st) -> None:
        base = it["atco"]
        for gf in self.o.greffes:
            if it["c"] not in gf["cmds"] or (gf["with_value"] and not it["vals"]) \
                    or gf["unless_group"] in groups or any(q in base for q in gf["unless_said"]):
                continue
            if gf["both"]:                        # tirée séparément de chaque côté
                for side in ("atco", "pilot"):
                    if it[side] and self.chance(gf["p"]):
                        it[side] = re.sub(rf"\b{gf['word']}\b", f"{gf['word']} {gf['texts'][0]}",
                                          it[side], count=1)
                continue
            if any(st.get(("once", k)) for k in gf["slots"].values()) or not self.chance(gf["p"]):
                continue
            vals = {ph: self.draw(k, it["c"], st) for ph, k in gf["slots"].items()}
            text = self.graft_text(gf, it, vals)
            it["atco"] = f"{text} {it['atco']}" if gf["place"].startswith("avant") \
                else f"{it['atco']} {text}"
            it["al"].setdefault("grafts", []).append(gf["key"])
            for ph, v in vals.items():
                it["al"][{"r": "rate"}.get(ph, ph)] = v.canon
            if it["pilot"] and gf["reread"] is not None and self.chance(gf["reread"]):
                it["pilot"] += " " + (text if gf["same"] else self.graft_text(gf, it, vals))
                it["pl"].setdefault("grafts", []).append(gf["key"])

    # ── condition (« after {v} », « when ready »…) ──────────────────────────
    def condition(self, items, st):
        o = self.o
        if not self.chance(self.P("_CONDITION_PROB")):
            return None
        hosts = [i for i, it in enumerate(items) if o.cmd[it["c"]]["conds"]]
        if not hosts:
            return None
        h = self.pick(hosts)
        groups = {o.cmd[it["c"]]["group"] for it in items}
        cands = [o.cond[x] for x in o.cmd[items[h]["c"]]["conds"]
                 if not o.cond[x]["ban"] & groups
                 and not any(st.get(("once", k)) for k in o.cond[x]["slots"].values())]
        if not cands:
            return None
        chosen = [self.wpick(cands, [c["w"] for c in cands])]
        others = [c for c in cands if c["conn"] != chosen[0]["conn"]]
        if others and self.chance(self.P("_MULTI_CONDITION_PROB")):
            chosen.append(self.pick(others))
        labels = []
        for cd in chosen:
            vals = self.values(cd["text"], cd["slots"], None, st)
            v = [x.canon for x in vals.values()]
            labels.append({"connector": cd["conn"], "text": self.fill(cd["text"], vals),
                           "value": v[0] if len(v) == 1 else v or None,
                           "host_command": o.cmd[items[h]["c"]]["name"], "iri": loc(cd["iri"])})
        return h, " ".join(l["text"] for l in labels), labels

    # ── éléments d'un tour ──────────────────────────────────────────────────
    def usable(self, lst: str) -> bool:
        """Une liste de phrases sert si tous ses emplacements sont typés ou remplis."""
        key = ("usable", lst)
        if key not in self._rx:
            known = set(self.o.slots(lst))
            self._rx[key] = lst not in self.o.fill_from.values() and (   # pas une liste de mots de remplissage
                bool(self.o.weighted(lst)) or lst in self.o.fill_from
                or all(set(SLOT.findall(w)) <= known for w in self.o.words(lst)))
        return self._rx[key]

    def from_lists(self, lists, st=None) -> str | None:
        """Une phrase tirée dans les listes d'un élément : au prorata du poids des
        listes s'il est écrit, puis remplissage de ses emplacements."""
        lists = [l for l in lists if self.usable(l)]
        if not lists:
            return None
        w = [self.o.num(l, "poidsDeLaListe") for l in lists]
        if len(lists) > 1 and all(x is not None for x in w):
            lst = self.wpick(lists, w)
        else:
            lst = self.wpick(lists, [max(1, len(self.reg(l))) for l in lists])
        weighted = self.o.weighted(lst)
        if weighted:
            text = self.wpick([x[0] for x in weighted], [x[1] for x in weighted])
        else:
            pool = self.reg(lst)
            if not pool:
                return None
            text = self.pick(pool)
        slots = self.o.slots(lst)
        if slots:
            return self.fill(text, self.values(text, slots, None, st if st is not None else {}))
        filler = self.o.fill_from.get(lst)
        if filler and SLOT.search(text):
            return SLOT.sub(lambda m: self.pick(self.reg(filler)), text)
        return text

    def element(self, name: str, side: str, st=None) -> str | None:
        e = self.o.elem.get(name)
        if not e or not self.chance(e[side]):
            return None
        return self.from_lists(e["lists"], st)

    def pilot_request(self, chain, st):
        """Demande du pilote : une commande qu'il peut demander, formulée dans une
        tournure de demande ; ni un groupe déjà utilisé ni un groupe contraire."""
        o, e = self.o, self.o.elem.get("DemandeDuPilote")
        if not e or not self.chance(e["P"]):
            return None
        lists = [l for l in e["lists"] if l in o.fill_from]
        if not lists:
            return None
        lst = self.pick(lists)
        groups = {o.cmd[x]["group"] for x in chain}
        pool = [c for c in self.pool if o.fill_from[lst] in o.cmd[c]["sets"]
                and o.cmd[c]["group"] not in groups
                and not o.group[o.cmd[c]["group"]]["bad"] & groups]
        if not pool:
            return None
        c = self.pick(pool)
        fc = self.atco_form(o.cmd[c])
        vals = self.values(fc["text"], fc["slots"], c, dict(st))
        wrapper = self.pick(o.words(lst))
        v = vals.get("v") or next(iter(vals.values()), None)
        return SLOT.sub(lambda m: self.fill(fc["text"], vals), wrapper), {
            "command": o.cmd[c]["name"], "value": v.canon if v else None, "request": True,
            "formulation": SLOT.sub(lambda m: fc["text"], wrapper)}

    # ── urgence ─────────────────────────────────────────────────────────────
    def emergency_fill(self, text: str, st) -> str:
        """Remplit les emplacements d'une phrase d'urgence, règle après règle."""
        for f in self.o.fills:
            def sub(_m, f=f):
                tpl = self.pick(f["to"])
                return self.fill(tpl, self.values(tpl, f["slots"], None, st)) if f["slots"] else tpl
            text = re.sub(f["rx"], sub, text)
        return " ".join(text.split())

    def emergency(self):
        if self.force_emergency:
            return next((e for e in self.o.emergencies if e["key"] == self.force_emergency), None)
        return self.exclusive([(e, e["p"]) for e in self.o.emergencies])

    # ── ordonner un tour de parole ──────────────────────────────────────────
    def turn(self, side: str, parts: dict, emergency: bool, distress_word: str | None):
        """Choisit l'ordre du tour (en cascade), place les éléments présents, puis
        applique les retouches. `parts` : (élément, partie) → morceaux à dire."""
        o, draws = self.o, {}

        def drawn(name):
            if name not in draws:
                draws[name] = self.chance(self.P(name))
            return draws[name]
        mine = [x for x in o.orders if x["side"] == side]
        mine = [x for x in mine if x["emergency"]] if emergency and any(
            x["emergency"] for x in mine) else [x for x in mine if not x["emergency"]]
        order = next(x for x in mine if all(parts.get((n, None)) for n in x["need"])
                     and all(drawn(d) for d in x["draws"]))
        segs = []                                  # (texte, élément, partie)
        anchor = 0
        for elem, part in order["positions"]:
            if elem == "Commande":
                anchor = len(segs)
            segs += [(t, elem, part) for t in parts.get((elem, part), [])]
        dis, word_used = "none", None
        for rt in o.retouches:
            if rt["type"] == "insertion":
                if rt["not_emergency"] and order["emergency"]:
                    continue
                if rt["p"] is not None:            # mot de l'échange, tiré par son paramètre
                    text = distress_word if self.chance(rt["p"]) else None
                else:
                    text = parts.get(("insert", rt["insert"]))
                    if text is None:
                        text = self.element(rt["insert"], side)
                idx = [i for i, s in enumerate(segs) if s[1] in rt["scope"] and s[2] != rt["except"]]
                if not text:
                    continue
                if rt["place"] == "entre deux morceaux":
                    if len(segs) < 2:
                        continue
                    at = self.r.randint(1, len(segs) - 1)
                    dis = text
                elif rt["place"] == "avant ou après":
                    if not idx:
                        continue
                    at = idx[0] if self.r.random() < 0.5 else idx[-1] + 1
                    word_used = text
                else:                              # n'importe où dans la portée
                    at = self.r.randint(idx[0], idx[-1] + 1) if idx else anchor
                    parts[("said", rt["insert"])] = text
                segs.insert(at, (text, rt["insert"], None))
        clean = " ".join(s[0] for s in segs if s[1] != "Hesitation")
        text = " ".join(s[0] for s in segs)
        for rt in o.retouches:
            if rt["type"] == "substitution" and self.chance(rt["p"]):
                rx = rf"\b{re.escape(rt['from'])}\b"
                text, clean = re.sub(rx, rt["to"], text), re.sub(rx, rt["to"], clean)
        return text, clean, dis, word_used

    def join(self, clauses, side):
        """Retouche de liaison : deux commandes qui se suivent reliées par un mot."""
        rt = next((r for r in self.o.retouches if r["type"] == "liaison"), None)
        e = self.o.elem.get(rt["insert"]) if rt else None
        out = []
        for cl in clauses:
            word = self.from_lists(e["lists"]) if e and out and self.chance(e[side]) else None
            if word:
                out[-1] = f"{out[-1]} {word} {cl}"
            else:
                out.append(cl)
        return out

    # ── un échange complet ──────────────────────────────────────────────────
    def exchange(self, seed_cmd=None) -> dict:
        o, r = self.o, self.r
        seed = seed_cmd or self.wpick(self.pool, [o.cmd[c]["w"] for c in self.pool])
        spoken, icao = self.callsign()
        chain = self.chain(seed)
        groups = {o.cmd[c]["group"] for c in chain}
        st = {"cap": {}, "cap_kinds": {k for kinds, _t, _c in o.caps for k in kinds}}
        for kinds, trigger, cap in o.caps:
            if any(trigger in o.cmd[c]["sets"] for c in chain):
                st["cap"].update({k: cap for k in kinds})
        items = []
        for c in chain:
            d = o.cmd[c]
            fc = self.atco_form(d)
            vals = self.values(fc["text"], fc["slots"], c, st)
            it = {"c": c, "d": d, "fc": fc, "vals": vals, "atco": self.fill(fc["text"], vals)}
            self.self_correct(it)
            items.append(it)
        n_valued = sum(bool(it["vals"]) for it in items)
        for it in items:
            fp = it["fp"] = self.pilot_form(it["d"], it["fc"], it["vals"], n_valued)
            it["pilot"] = self.fill(fp["text"], it["vals"]) if fp else ""
            main = it["vals"].get("v") or next(iter(it["vals"].values()), None)
            value = main.canon if main else None
            it["al"] = {"command": it["d"]["name"], "value": value,
                        "formulation": it["fc"]["text"], "iri": loc(it["c"]),
                        "formulation_iri": loc(it["fc"]["iri"]),
                        "values": {ph: v.canon for ph, v in it["vals"].items()}}
            for ph, v in it["vals"].items():       # un point remplacé par une balise
                if v.kind != it["fc"]["slots"].get(ph) and v.comps.get("type"):
                    it["al"]["navaid_type"] = v.comps["type"]
            if it.get("corrected"):
                it["al"].update(self_correction=True, corrected_from=it["corrected"])
            it["pl"] = {"command": it["d"]["name"], "value": value,
                        "formulation": fp["text"], "formulation_iri": loc(fp["iri"])} if fp else None
            self.graft(it, groups, st)

        # une erreur de collationnement au plus par échange, tirage exclusif
        p_cmd, p_val = self.P("_READBACK_CMD_ERROR_PROB"), self.P("_READBACK_VALUE_ERROR_PROB")
        kind = self.force_error or self.exclusive([("command", p_cmd), ("value", p_val)])
        rb = None
        if kind:
            order = [it for it in items if it["fp"]]
            r.shuffle(order)
            for it in order:
                if (self.command_error if kind == "command" else self.value_error)(it):
                    rb = kind
                    break

        cond = self.condition(items, st)
        cond_read = False
        if cond:
            h, text, cond_labels = cond
            items[h]["atco"] += f" {text}"
            if items[h]["pilot"] and self.chance(self.P("_PILOT_COND_READBACK_PROB")):
                items[h]["pilot"] += f" {text}"
                cond_read = True

        a = {("Commande", None): self.join([it["atco"] for it in items], "C")}
        p = {("Commande", None): self.join([it["pilot"] for it in items if it["pilot"]], "P")}
        pilot_labels = [it["pl"] for it in items if it["pl"]]
        request = self.pilot_request(chain, st)
        if request:
            p[("DemandeDuPilote", None)] = [request[0]]
            pilot_labels.append(request[1])
        for name in ("CompteRenduDePosition", "DeclarationDuPilote"):
            t = self.element(name, "P", st)
            if t:
                p[(name, None)] = [t]
        statement = (p.get(("DeclarationDuPilote", None)) or [None])[0]
        if statement:
            pilot_labels.append({"command": "PILOT_STATEMENT", "text": statement})
        added = []
        for lst in o.elem.get("AjoutDuControleur", {}).get("lists", []):
            for text, freq, tag in o.weighted(lst):
                if tag.startswith("sauf=") and A(tag[5:]) in groups:
                    continue
                if self.chance(freq):
                    added.append(text)
                    a.setdefault(("AjoutDuControleur", "ouverture" if tag == "ouverture" else "fin"),
                                 []).append(text)
        deco = {}
        for who, side, parts in (("atco", "C", a), ("pilot", "P", p)):
            for key, elem in (("greeting", "Salutation"), ("social", "InterjectionSociale"),
                              ("closing", "FormuleDeCloture"), ("pre_callsign", "MotAvantStation")):
                deco[f"{who}_{key}"] = t = self.element(elem, side)
                if t:
                    parts[(elem, None)] = [t]
            parts[("Indicatif", None)] = [spoken]
        filler = self.element("Acquiescement", "P")
        if filler:
            p[("Acquiescement", None)] = [filler]
        station = self.element("AnnonceDeStation", "C")
        station = fold(station) if station else None
        if station:
            a[("AnnonceDeStation", None)] = [station]
        # un élément sans celui qu'il exige n'est pas dit (« it's » sans station)
        deco_key = {"Salutation": "greeting", "InterjectionSociale": "social",
                    "FormuleDeCloture": "closing", "MotAvantStation": "pre_callsign"}
        for who, parts in (("atco", a), ("pilot", p)):
            for key in [k for k in parts if o.requires.get(k[0])
                        and (o.requires[k[0]], None) not in parts]:
                del parts[key]
                if key[0] in deco_key:
                    deco[f"{who}_{deco_key[key[0]]}"] = None

        emerg, pilot_emergency = self.emergency(), None
        words = [w for l in o.elem.get("MotDeDetresse", {}).get("lists", []) for w in o.words(l)]
        distress = emerg["word"] if emerg else (self.pick(words) if words else None)
        if emerg:
            failure = self.pick(self.reg(emerg["failures"]))
            p[("MotCleDUrgence", None)] = [emerg["keyword"]]
            p[("NatureDeLaPanne", None)] = [failure]
            if station:
                p[("AnnonceDeStation", None)] = [station]
            pilot_emergency = {"type": emerg["key"][len("urgence_"):], "failure": failure,
                               "station": station, "pilot_request": None, "atco_response": None}
            if self.chance(emerg["follow"]):
                who = "DemandeDUrgence" if self.chance(emerg["pilot_share"]) else "ReponseDUrgence"
                pool = [w for l in o.elem.get(who, {}).get("lists", []) for w in self.reg(l)]
                if pool:
                    text = self.emergency_fill(self.pick(pool), st)
                    (p if who == "DemandeDUrgence" else a)[(who, None)] = [text]
                    pilot_emergency["pilot_request" if who == "DemandeDUrgence"
                                    else "atco_response"] = text

        atco_text, atco_clean, atco_dis, a_word = self.turn("C", a, False, distress)
        pilot_text, pilot_clean, pilot_dis, p_word = self.turn("P", p, bool(emerg), distress)
        if p_word and not pilot_emergency:
            pilot_emergency = {"type": p_word, "failure": None, "station": station,
                               "pilot_request": None, "atco_response": None,
                               "source": "callsign_distress"}
        return {"engine": "ontology", "region": self.region,
                "seed_command": o.cmd[seed]["name"],
                "callsign_spoken": spoken, "callsign_icao": icao,
                "atco_text": atco_text, "pilot_text": pilot_text,
                "transcript_atco_clean": atco_clean, "transcript_pilot_clean": pilot_clean,
                "atco_disfluency": atco_dis, "pilot_disfluency": pilot_dis,
                **deco, "pilot_filler": filler, "atco_station": station,
                "atco_condition": cond[2] if cond else None,
                "pilot_condition_readback": cond_read,
                "atco_repair": a.get(("said", "DemandeDeRepetition")),
                "pilot_repair": p.get(("said", "DemandeDeRepetition")),
                "atco_additions": added, "pilot_request": request[1] if request else None,
                "pilot_posreport": (p.get(("CompteRenduDePosition", None)) or [None])[0],
                "pilot_statement": {"command": "PILOT_STATEMENT", "text": statement}
                if statement else None,
                "atco_callsign_distress": a_word, "pilot_callsign_distress": p_word,
                "pilot_emergency": pilot_emergency,
                "readback_error_kind": rb,
                "atco_labels": [it["al"] for it in items], "pilot_labels": pilot_labels}


def describe(ex: dict, o: Ontology, i: int) -> str:
    lines = [f"#{i}  région : {o.regions.get(ex['region'], ex['region'])}",
             f"  Contrôleur : {ex['atco_text']}", f"  Pilote     : {ex['pilot_text']}"]
    for lab in ex["atco_labels"]:
        v = ", ".join(f"{k} = {x}" for k, x in lab["values"].items())
        more = "".join(f" ; {g[len('greffe_'):]}" for g in lab.get("grafts", []))
        more += " ; auto-correction" if lab.get("self_correction") else ""
        lines.append(f"    · {o.cmd[A(lab['iri'])]['label']} [{lab['command']}]"
                     + (f" — {v}" if v else "") + more)
    for c in ex["atco_condition"] or []:
        lines.append(f"    · condition « {c['text']} » sur {c['host_command']}")
    if ex["pilot_emergency"]:
        lines.append(f"    · URGENCE : {ex['pilot_emergency']['type']}")
    if ex["readback_error_kind"]:
        lines.append(f"    · ERREUR DE COLLATIONNEMENT simulée : {ex['readback_error_kind']}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Génère des échanges contrôleur–pilote à partir "
                                             "de l'ontologie OWL.")
    ap.add_argument("-n", "--number", type=int, default=10, help="nombre d'échanges [10]")
    ap.add_argument("--owl", type=Path, default=HERE / "atc_ontology.owl",
                    help="fichier de l'ontologie (.owl ou .ttl)")
    ap.add_argument("--region", default="UNIFORME",
                    help="région : ses distributions ADS-B (niveaux, caps, QNH, vitesses, "
                         "compagnies, pistes, aéroports) et ses registres (stations, points, "
                         "balises) ; voir --list-regions. UNIFORME = tout le domaine [défaut]")
    ap.add_argument("--phase", choices=("enroute", "approach", "tower"),
                    help="ne garder que les commandes admises dans cette phase de vol")
    ap.add_argument("--command", help="nom technique de la commande principale (ex. DESCEND_FL)")
    ap.add_argument("--error", choices=("value", "command"),
                    help="forcer une erreur de collationnement dans chaque échange")
    ap.add_argument("--emergency", choices=("mayday", "panpan"),
                    help="forcer une déclaration d'urgence dans chaque échange")
    ap.add_argument("--seed", type=int, default=None, help="graine (tirage reproductible)")
    ap.add_argument("--out", type=Path, help="fichier JSONL de sortie (sinon texte à l'écran)")
    ap.add_argument("--list-regions", action="store_true", help="lister les régions et sortir")
    args = ap.parse_args(argv)

    onto = Ontology(args.owl)
    if args.list_regions:
        for k, label in sorted(onto.regions.items()):
            n = sum(len(v) for (_r, reg), v in onto.regional.items() if reg == k)
            print(f"{k:14s} {label}" + (f" — {n} stations, points et balises" if n else ""))
        return 0
    gen = Generator(onto, seed=args.seed, region=args.region, phase=args.phase)
    gen.force_error = args.error
    gen.force_emergency = "urgence_" + args.emergency if args.emergency else None
    seed_cmd = None
    if args.command:
        seed_cmd = onto.by_name.get(args.command)
        if seed_cmd is None:
            raise SystemExit(f"Commande inconnue : {args.command}")
    out = open(args.out, "w", encoding="utf-8") if args.out else None
    seen = Counter()
    for i in range(1, args.number + 1):
        ex = gen.exchange(seed_cmd)
        seen.update(lab["command"] for lab in ex["atco_labels"])
        if out:
            out.write(json.dumps(ex, ensure_ascii=False) + "\n")
        else:
            print(describe(ex, onto, i), end="\n\n")
    if out:
        out.close()
        print(f"{args.number} échanges écrits dans {args.out} — {sum(seen.values())} commandes, "
              f"{len(seen)} types distincts.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
