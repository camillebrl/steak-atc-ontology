#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["rdflib>=7"]
# ///
"""Applique les modifications VALIDÉES à l'ontologie.

    uv run apply_contributions.py            # applique contributions.json, régénère, vérifie
    uv run apply_contributions.py --dry-run  # dit ce qui serait fait, n'écrit rien
    uv run apply_contributions.py --check    # échoue s'il reste une entrée non appliquée

Une proposition faite depuis la page (« Proposer une modification ») n'a aucun
effet tant qu'elle n'est pas recopiée ici, dans `contributions.json`, par le
responsable de l'ontologie. Chaque entrée :

    {"id": "2026-001", "date": "2026-11-20", "auteur": "…",
     "cible": "cmd_DESCEND_FL", "relation": "formuleePar",
     "action": "ajouter", "texte": "descend now flight level {v}"}

    cible      identifiant de la fiche (fin de son adresse, visible sur la page)
    relation   rubrique de la fiche que l'on modifie :
                 formuleePar / collationneePar   formulations d'une commande
                 porteCondition                  conditions possibles d'une commande
                                                 ou d'un groupe (« emplacements »
                                                 donne le type de chaque {…})
                 contientExpression / valeurDuRegistre   valeurs d'une liste
                 valeursAdmises                  valeurs d'une plage numérique
                 frequence, poids, valeur…       un nombre de la fiche
    action     ajouter | retirer | corriger (corriger : pour un nombre)
    texte      ce que l'on ajoute, retire, ou la nouvelle valeur du nombre

Le script modifie `atc_ontology.owl`, réécrit `atc_ontology.ttl` et `ontology.js`
(les données de la page), inscrit chaque modification dans l'ontologie (catégorie
« Modification validée ») et fait tourner le générateur d'échanges sur le résultat.
Une entrée déjà appliquée est ignorée ; une entrée invalide arrête tout, rien
n'est écrit.
"""
from __future__ import annotations

import argparse
import datetime
import importlib.util
import json
import re
import sys
from pathlib import Path

from rdflib import BNode, Graph, Literal, URIRef
from rdflib.collection import Collection
from rdflib.namespace import OWL, RDF, RDFS, XSD

NS = "http://steak-atc.org/ontologie#"
HERE = Path(__file__).resolve().parent
SLOT = re.compile(r"\{(\w+)\}")
# mêmes abréviations que la page (index.html les redéploie)
PREFIXES = {"a:": NS, "r:": str(RDF), "s:": str(RDFS), "o:": str(OWL), "x:": str(XSD)}


def A(local: str) -> URIRef:
    return URIRef(NS + local)


class Refus(Exception):
    """Entrée de contributions.json qui ne peut pas être appliquée."""


# ── outils sur le graphe ─────────────────────────────────────────────────────
def isa(g, x, cls: str) -> bool:
    return (x, RDF.type, A(cls)) in g


def only_list(g, cls, prop: str):
    """(classe anonyme, liste) de la restriction « seulement parmi » d'une classe."""
    for r in g.objects(cls, RDFS.subClassOf):
        if isinstance(r, BNode) and g.value(r, OWL.onProperty) == A(prop):
            filler = g.value(r, OWL.allValuesFrom)
            head = g.value(filler, OWL.oneOf) if filler is not None else None
            if head is not None:
                return filler, head
    return None, None


def add_to_only(g, cls, prop: str, item) -> None:
    filler, head = only_list(g, cls, prop)
    if head is not None:
        if item not in Collection(g, head):
            Collection(g, head).append(item)
        return
    # la classe n'admettait rien pour cette relation (« au plus 0 ») : on ouvre la liste
    for r in list(g.objects(cls, RDFS.subClassOf)):
        if isinstance(r, BNode) and g.value(r, OWL.onProperty) == A(prop):
            g.remove((cls, RDFS.subClassOf, r))
            g.remove((r, None, None))
    r, filler, head = BNode(), BNode(), BNode()
    Collection(g, head, [item])
    g.add((filler, RDF.type, OWL.Class))
    g.add((filler, OWL.oneOf, head))
    for t in ((r, RDF.type, OWL.Restriction), (r, OWL.onProperty, A(prop)),
              (r, OWL.allValuesFrom, filler), (cls, RDFS.subClassOf, r)):
        g.add(t)


def remove_from_only(g, cls, prop: str, item) -> None:
    filler, head = only_list(g, cls, prop)
    items = list(Collection(g, head)) if head is not None else []
    if item not in items:
        raise Refus("cette valeur ne figure pas dans la rubrique")
    if len(items) == 1:
        raise Refus("c'est la dernière valeur de la rubrique : elle ne peut pas être retirée")
    items.remove(item)
    Collection(g, head).clear()
    g.remove((filler, OWL.oneOf, head))
    new = BNode()
    Collection(g, new, items)
    g.add((filler, OWL.oneOf, new))


def slots_of(g, s) -> dict[str, str]:
    return dict(str(x).split("=", 1) for x in g.objects(s, A("emplacementNomme")))


def set_slots(g, s, text: str, known: dict[str, str]) -> None:
    for ph in dict.fromkeys(SLOT.findall(text)):
        if ph not in known:
            raise Refus(f"emplacement {{{ph}}} inconnu ici (connus : "
                        f"{', '.join('{' + k + '}' for k in sorted(known)) or 'aucun'}) — "
                        f"donner son type dans « emplacements »")
        if not isa(g, A("val_" + known[ph]), "TypeDeValeur"):
            raise Refus(f"type de valeur inconnu : {known[ph]}")
        g.add((s, A("emplacementNomme"), Literal(f"{ph}={known[ph]}")))
        g.add((s, A("aPourEmplacement"), A("val_" + known[ph])))


def commands_of(g, target) -> list:
    if isa(g, target, "TypeDeCommande"):
        return [target]
    if isa(g, target, "GroupeDeCommandes"):
        return sorted(c for c in g.subjects(RDFS.subClassOf, target) if isa(g, c, "TypeDeCommande"))
    raise Refus("la cible doit être une commande (cmd_…) ou un groupe de commandes (grp_…)")


def number(text) -> float:
    try:
        return float(str(text).replace(",", ".").replace("%", "").strip())
    except ValueError:
        raise Refus(f"« {text} » n'est pas un nombre") from None


# ── une modification par rubrique ────────────────────────────────────────────
def formulation(g, e, target, new_id) -> str:
    cmds = commands_of(g, target)
    if len(cmds) != 1:
        raise Refus("une formulation s'ajoute à UNE commande (cmd_…)")
    cmd, prop, text = cmds[0], e["relation"], e["texte"].strip()
    side = "FormulationControleur" if prop == "formuleePar" else "FormulationPilote"
    _f, head = only_list(g, cmd, prop)
    current = list(Collection(g, head)) if head is not None else []
    same = [f for f in current if str(g.value(f, A("texte"))) == text]
    if e["action"] == "retirer":
        if not same:
            raise Refus("cette formulation ne figure pas dans la fiche")
        remove_from_only(g, cmd, prop, same[0])
        return f"formulation retirée de {target.split('#')[1]}"
    if same:
        raise Refus("cette formulation existe déjà")
    known = {}
    for p in ("formuleePar", "collationneePar"):      # emplacements déjà connus de la commande
        _f2, h = only_list(g, cmd, p)
        for f in (Collection(g, h) if h is not None else []):
            known.update(slots_of(g, f))
    known.update(e.get("emplacements") or {})
    prefix = "fc" if prop == "formuleePar" else "fp"
    f = A(f"{prefix}_{str(cmd).split('#cmd_')[1]}_{new_id}")
    for t in ((f, RDF.type, OWL.NamedIndividual), (f, RDF.type, A(side)),
              (f, RDFS.label, Literal(f"« {text} »", lang="fr")), (f, A("texte"), Literal(text))):
        g.add(t)
    set_slots(g, f, text, known)
    add_to_only(g, cmd, prop, f)
    return f"formulation ajoutée à {target.split('#')[1]} : {f.split('#')[1]}", f


def condition(g, e, target, new_id):
    text = e["texte"].strip()
    cmds = commands_of(g, target)
    same = [c for c in g.subjects(A("gabarit"), Literal(text))]
    if e["action"] == "retirer":
        if not same:
            raise Refus("cette condition n'existe pas")
        for cmd in cmds:
            remove_from_only(g, cmd, "porteCondition", same[0])
        return f"condition retirée de {len(cmds)} commande(s)"
    c = same[0] if same else A(f"cond_{new_id}")
    if not same:
        for t in ((c, RDF.type, OWL.NamedIndividual), (c, RDF.type, A("Condition")),
                  (c, RDFS.label, Literal(f"« {text} »", lang="fr")),
                  (c, A("gabarit"), Literal(text)), (c, A("connecteur"), Literal(text.split()[0])),
                  (c, A("poids"), Literal(float(e.get("poids", 1))))):
            g.add(t)
        set_slots(g, c, text, dict(e.get("emplacements") or {}))
    for cmd in cmds:
        add_to_only(g, cmd, "porteCondition", c)
    return f"condition ajoutée à {len(cmds)} commande(s) : {c.split('#')[1]}", c


def list_value(g, e, target):
    if not (isa(g, target, "Lexique") or isa(g, target, "RegistreDeNoms")):
        raise Refus("la cible doit être une liste de valeurs (lex_… ou reg_…)")
    prop = A("valeurDuRegistre" if (target, A("valeurDuRegistre"), None) in g
             else "contientExpression")
    lit = Literal(e["texte"].strip())
    has = (target, prop, lit) in g
    if e["action"] == "retirer":
        if not has:
            raise Refus("cette valeur ne figure pas dans la liste")
        g.remove((target, prop, lit))
    elif has:
        raise Refus("cette valeur est déjà dans la liste")
    else:
        g.add((target, prop, lit))
    if g.value(target, A("nombreDeValeurs")) is not None:
        g.set((target, A("nombreDeValeurs"), Literal(len(set(g.objects(target, prop))))))
    return f"valeur {'retirée de' if e['action'] == 'retirer' else 'ajoutée à'} {target.split('#')[1]}"


def range_value(g, e, target):
    if not isa(g, target, "PlageNumerique"):
        raise Refus("la cible doit être une plage numérique (dom_… ou plage_…)")
    adm = g.value(target, A("valeursAdmises"))
    if adm is None:
        raise Refus("cette plage est donnée par ses bornes : corriger valeurMin / valeurMax")
    x = number(e["texte"])
    vals = [float(v) for v in str(adm).split(",")]
    if e["action"] == "retirer":
        if x not in vals or len(vals) == 1:
            raise Refus("valeur absente de la plage, ou dernière valeur")
        vals.remove(x)
    elif x in vals:
        raise Refus("cette valeur est déjà dans la plage")
    else:
        vals.append(x)
    vals.sort()

    def show(v):
        return str(int(v)) if v == int(v) else str(v)
    g.set((target, A("valeursAdmises"), Literal(", ".join(show(v) for v in vals))))
    g.set((target, A("nombreDeValeurs"), Literal(len(vals))))
    g.set((target, A("valeurMin"), Literal(vals[0])))
    g.set((target, A("valeurMax"), Literal(vals[-1])))
    g.set((target, A("enClair"), Literal(f"{len(vals)} valeurs de {show(vals[0])} à {show(vals[-1])}",
                                         lang="fr")))
    g.remove((target, A("pas"), None))                # la plage n'est plus régulière
    # la forme exacte des valeurs du type suit (liste fermée ou bornes)
    for kind in g.subjects(A("aPourPlage"), target):
        for r in g.objects(kind, RDFS.subClassOf):
            if not isinstance(r, BNode) or g.value(r, OWL.onProperty) != A("valeurCanonique"):
                continue
            dr = g.value(r, OWL.allValuesFrom)
            head = g.value(dr, OWL.oneOf)
            if head is not None:
                old = list(Collection(g, head))
                dt = old[0].datatype if old else None
                Collection(g, head).clear()
                g.remove((dr, OWL.oneOf, head))
                new = BNode()
                Collection(g, new, [Literal(show(v), datatype=dt) for v in vals])
                g.add((dr, OWL.oneOf, new))
            for facet in Collection(g, g.value(dr, OWL.withRestrictions)) \
                    if g.value(dr, OWL.withRestrictions) is not None else []:
                for p, bound in ((XSD.minInclusive, vals[0]), (XSD.maxInclusive, vals[-1])):
                    cur = g.value(facet, p)
                    if cur is not None:
                        g.set((facet, p, Literal(show(bound), datatype=cur.datatype)))
    return f"plage {target.split('#')[1]} : {len(vals)} valeurs"


def correct_number(g, e, target):
    prop = A(e["relation"])
    cur = g.value(target, prop)
    if cur is None:
        raise Refus(f"la fiche n'a pas de rubrique « {e['relation']} »")
    number(cur)                                        # la rubrique doit être un nombre
    x = number(e["texte"])
    whole = cur.datatype == XSD.integer or (cur.datatype is None and str(cur).isdigit())
    if whole and x != int(x):
        raise Refus("cette rubrique attend un nombre entier")
    g.set((target, prop, Literal(int(x) if whole else x, datatype=cur.datatype)))
    clair = g.value(target, A("enClair"))
    if clair is not None and re.match(r"^[\d,.]+ %", str(clair)) and 0 <= x <= 1:
        pct = f"{x * 100:.3g}".replace(".", ",")       # le texte affiché suit le nombre
        g.set((target, A("enClair"), Literal(re.sub(r"^[\d,.]+ %( — environ.*)?", pct + " %",
                                                    str(clair)), lang=clair.language)))
    return f"{target.split('#')[1]} : {e['relation']} = {x} (au lieu de {cur})"


# ── application ──────────────────────────────────────────────────────────────
def declare(g) -> None:
    """Catégorie qui garde la trace des modifications dans l'ontologie elle-même."""
    if (A("Contribution"), RDF.type, OWL.Class) in g:
        return
    c = A("Contribution")
    g.add((c, RDF.type, OWL.Class))
    g.add((c, RDFS.label, Literal("Modification validée", lang="fr")))
    g.add((c, RDFS.comment, Literal(
        "Modification proposée par un utilisateur de la page, relue et acceptée par le "
        "responsable de l'ontologie, puis appliquée au fichier OWL.", lang="fr")))
    g.add((c, A("rang"), Literal(900)))
    for local, kind, label, inverse in (
            ("porteSur", OWL.ObjectProperty, "fiche modifiée", "modifications validées"),
            ("aAjoute", OWL.ObjectProperty, "a ajouté", "ajouté par la modification"),
            ("auteur", OWL.DatatypeProperty, "proposée par", None),
            ("dateDeValidation", OWL.DatatypeProperty, "validée le", None),
            ("nature", OWL.DatatypeProperty, "nature de la modification", None),
            ("texteDeLaModification", OWL.DatatypeProperty, "texte", None)):
        g.add((A(local), RDF.type, kind))
        g.add((A(local), RDFS.label, Literal(label, lang="fr")))
        if inverse:
            g.add((A(local), A("libelleInverse"), Literal(inverse, lang="fr")))


def apply(g: Graph, entries: list[dict]) -> list[str]:
    """Applique les entrées non encore appliquées ; lève `Refus` à la première invalide."""
    done = []
    for e in entries:
        for key in ("id", "cible", "relation", "action", "texte"):
            if not str(e.get(key, "")).strip():
                raise Refus(f"entrée {e.get('id', '?')} : champ « {key} » manquant")
        new_id = "c" + re.sub(r"[^A-Za-z0-9]+", "_", str(e["id"]))
        rec = A("contrib_" + new_id[1:])
        if (rec, RDF.type, A("Contribution")) in g:
            continue
        target, rel, action = A(e["cible"]), e["relation"], e["action"]
        try:
            if (target, None, None) not in g:
                raise Refus(f"fiche inconnue : {e['cible']}")
            if action not in ("ajouter", "retirer", "corriger"):
                raise Refus(f"action inconnue : {action}")
            added = None
            if action == "corriger":
                msg = correct_number(g, e, target)
            elif rel in ("formuleePar", "collationneePar"):
                msg = formulation(g, e, target, new_id)
            elif rel == "porteCondition":
                msg = condition(g, e, target, new_id)
            elif rel in ("contientExpression", "valeurDuRegistre"):
                msg = list_value(g, e, target)
            elif rel == "valeursAdmises":
                msg = range_value(g, e, target)
            else:
                raise Refus(f"rubrique « {rel} » : seul « corriger » (un nombre) est possible")
            if isinstance(msg, tuple):
                msg, added = msg
        except Refus as err:
            raise Refus(f"entrée {e['id']} ({e['cible']} / {rel}) : {err}") from None
        declare(g)
        label = {"ajouter": "Ajout", "retirer": "Retrait", "corriger": "Correction"}[action]
        g.add((rec, RDF.type, OWL.NamedIndividual))
        g.add((rec, RDF.type, A("Contribution")))
        g.add((rec, RDFS.label, Literal(f"{label} n° {e['id']} — « {e['texte']} »", lang="fr")))
        g.add((rec, A("porteSur"), target))
        g.add((rec, A("nature"), Literal(f"{action} — {rel}")))
        g.add((rec, A("texteDeLaModification"), Literal(str(e["texte"]))))
        g.add((rec, A("dateDeValidation"), Literal(str(e.get("date") or datetime.date.today()))))
        if e.get("auteur"):
            g.add((rec, A("auteur"), Literal(str(e["auteur"]))))
        if e.get("note"):
            g.add((rec, RDFS.comment, Literal(str(e["note"]), lang="fr")))
        if added is not None:
            g.add((rec, A("aAjoute"), added))
        done.append(f"n° {e['id']} — {msg}")
    return done


def write(g: Graph, folder: Path, site: Path | None = None) -> None:
    """Fichier OWL, sa copie Turtle, et les données de la page (mêmes triplets)."""
    owl = folder / "atc_ontology.owl"
    g.serialize(owl, format="xml")       # « xml » : « pretty-xml » perd des listes RDF
    g.serialize(folder / "atc_ontology.ttl", format="turtle")
    lines = sorted(ln for ln in g.serialize(format="nt").splitlines() if ln.strip())
    nt = "\n".join(lines)
    for short, full in PREFIXES.items():
        nt = nt.replace("<" + full, "<" + short)
    payload = {"fichier": owl.name, "date": datetime.date.today().isoformat(),
               "prefixes": PREFIXES, "nt": nt}
    site = site or folder / "site.json"
    if site.exists():
        payload["site"] = json.loads(site.read_text(encoding="utf-8"))
    (folder / "ontology.js").write_text(
        "window.ONTOLOGY = " + json.dumps(payload, ensure_ascii=False) + ";\n", encoding="utf-8")


def selftest(folder: Path, owl: Path | None = None, n: int = 3000) -> str:
    """Le générateur d'échanges doit tourner sur l'ontologie modifiée, toutes commandes
    couvertes, sans emplacement resté vide."""
    spec = importlib.util.spec_from_file_location("generate_exchanges",
                                                  folder / "generate_exchanges.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    onto = mod.Ontology(owl or folder / "atc_ontology.owl")
    for c, d in onto.cmd.items():
        if not d["fc"]:
            raise Refus(f"la commande {d['name']} n'a plus de formulation du contrôleur")
    for f in onto.form.values():
        missing = set(SLOT.findall(f["text"])) - set(f["slots"])
        if missing:
            raise Refus(f"formulation « {f['text']} » : emplacement sans type {sorted(missing)}")
    gen, names, n_cmd = mod.Generator(onto, seed=0), sorted(onto.by_name), 0
    for i in range(n):
        ex = gen.exchange(onto.by_name[names[i % len(names)]] if i % 2 else None)
        n_cmd += len(ex["atco_labels"])
        if "{" in ex["atco_text"] + ex["pilot_text"]:
            raise Refus(f"emplacement non rempli : {ex['atco_text']} / {ex['pilot_text']}")
    return f"{n} échanges générés ({n_cmd} commandes, {len(names)} types de commande) sans erreur"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Applique contributions.json à l'ontologie.")
    ap.add_argument("--folder", type=Path, default=HERE, help="dossier de l'ontologie")
    ap.add_argument("--dry-run", action="store_true", help="ne rien écrire")
    ap.add_argument("--check", action="store_true",
                    help="ne rien écrire ; échouer si contributions.json contient une entrée "
                         "invalide ou pas encore appliquée (contrôle avant publication)")
    args = ap.parse_args(argv)
    path = args.folder / "contributions.json"
    entries = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    g = Graph().parse(args.folder / "atc_ontology.owl", format="xml")
    before = len(g)
    try:
        done = apply(g, entries)
    except Refus as err:
        print(f"REFUS — {err}\nRien n'a été écrit.", file=sys.stderr)
        return 1
    for line in done:
        print("  + " + line)
    print(f"{len(done)} modification(s) appliquée(s) sur {len(entries)} validée(s) "
          f"({len(entries) - len(done)} déjà en place) ; {before} → {len(g)} faits.")
    if args.check:
        if done:
            print("Des modifications validées ne sont pas appliquées au fichier OWL : lancer "
                  "apply_contributions.py puis publier le résultat.", file=sys.stderr)
            return 1
        print("Vérification : " + selftest(args.folder) + ".")
        return 0
    if args.dry_run:
        print("--dry-run : rien n'a été écrit.")
        return 0
    if not done and (args.folder / "ontology.js").exists():
        print("Vérification : " + selftest(args.folder) + ".")
        return 0
    # on écrit d'abord à part : les fichiers publiés ne changent que si la vérification passe
    tmp = args.folder / ".verification"
    tmp.mkdir(exist_ok=True)
    write(g, tmp, args.folder / "site.json")
    try:
        print("Vérification : " + selftest(args.folder, tmp / "atc_ontology.owl") + ".")
    except Exception as err:          # une ontologie que le générateur ne sait plus lire
        print(f"ÉCHEC DE LA VÉRIFICATION — {err}\nRien n'a été écrit.", file=sys.stderr)
        return 1
    for f in sorted(tmp.iterdir()):
        f.replace(args.folder / f.name)
    tmp.rmdir()
    print("Écrit : atc_ontology.owl, atc_ontology.ttl, ontology.js (données de la page).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
