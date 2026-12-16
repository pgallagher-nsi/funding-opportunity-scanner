"""
Donor check: does the donor Claude extracted appear in the listing?

It only raises a warning for a person to verify; it never changes a record. Listings name
donors in other languages ("Unión Europea", "Banque mondiale") or by acronym ("EU"),
while Claude writes them in English, so a literal word match gives false alarms. A donor counts
as found if any of these appear in the listing:

1. any word of four or more letters from the donor name (accents ignored);
2. an acronym in the donor name ("BMZ"), or the initials of its capitalised words
   ("European Union" -> "EU"), as a whole word in capitals;
3. any other name for the same donor in ALIASES (translations and acronyms) or in
   extra_donor_names in settings.toml.
"""

import re
import unicodedata

from settings import CFG

# Other names for common donors. Entries in capitals are acronyms, matched case-sensitively
# as whole words; the rest are matched without regard to case or accents.
ALIASES = [
    ["European Union", "EU", "UE", "Union européenne", "Unión Europea", "União Europeia", "European Commission",
     "Commission européenne", "ECHO", "INTPA", "Team Europe"],
    ["World Bank", "Banque mondiale", "Banco Mundial", "IDA", "IBRD", "BIRD"],
    ["USAID", "U.S. Agency for International Development", "United States Agency for International Development",
     "American people", "peuple américain"],
    ["U.S. Department of State", "Department of State", "State Department", "PEPFAR", "Département d'État"],
    ["U.S. Department of Agriculture", "USDA"],
    ["FCDO", "Foreign, Commonwealth & Development Office", "Foreign, Commonwealth and Development Office",
     "UK aid", "UKaid", "UK Government", "British Government"],
    ["BMZ", "German Federal Ministry for Economic Cooperation and Development", "Ministère fédéral allemand",
     "Bundesministerium"],
    ["GIZ", "Deutsche Gesellschaft für Internationale Zusammenarbeit"],
    ["KfW", "KfW Development Bank", "Kreditanstalt für Wiederaufbau"],
    ["AFD", "Agence française de développement", "French Development Agency"],
    ["Global Affairs Canada", "GAC", "Affaires mondiales Canada", "AMC", "Government of Canada",
     "Gouvernement du Canada"],
    ["SDC", "DDC", "Swiss Agency for Development and Cooperation", "Direction du développement et de la coopération",
     "Coopération suisse", "Swiss Development Cooperation"],
    ["Sida", "Swedish International Development Cooperation Agency"],
    ["Norad", "Norwegian Agency for Development Cooperation"],
    ["Danida", "Danish International Development Agency", "Ministry of Foreign Affairs of Denmark"],
    ["JICA", "Japan International Cooperation Agency", "Agence japonaise de coopération internationale"],
    ["KOICA", "Korea International Cooperation Agency"],
    ["Irish Aid", "Government of Ireland"],
    ["Enabel", "Belgian Development Agency", "Agence belge de développement"],
    ["LuxDev", "Luxembourg Agency for Development Cooperation"],
    ["UNICEF", "United Nations Children's Fund", "Fonds des Nations Unies pour l'enfance"],
    ["WFP", "PAM", "World Food Programme", "Programme alimentaire mondial", "Programa Mundial de Alimentos",
     "Programa Alimentar Mundial"],
    ["UNDP", "PNUD", "United Nations Development Programme", "Programme des Nations Unies pour le développement"],
    ["UNHCR", "HCR", "UN Refugee Agency", "Haut-Commissariat des Nations Unies pour les réfugiés"],
    ["FAO", "Food and Agriculture Organization", "Organisation des Nations Unies pour l'alimentation"],
    ["IFAD", "FIDA", "International Fund for Agricultural Development", "Fonds international de développement agricole"],
    ["WHO", "OMS", "World Health Organization", "Organisation mondiale de la santé"],
    ["Bill & Melinda Gates Foundation", "Gates Foundation", "BMGF", "Fondation Bill et Melinda Gates"],
    ["Global Fund", "Fonds mondial", "Fondo Mundial", "Fundo Global"],
    ["Gavi", "Vaccine Alliance"],
    ["Mastercard Foundation", "Fondation Mastercard"],
    ["African Development Bank", "AfDB", "BAD", "Banque africaine de développement",
     "Banco Africano de Desenvolvimento"],
    ["Asian Development Bank", "ADB", "Banque asiatique de développement"],
    ["Inter-American Development Bank", "IDB", "Banco Interamericano de Desarrollo"],
    ["European Investment Bank", "EIB", "BEI", "Banque européenne d'investissement"],
    ["Islamic Development Bank", "IsDB", "BID", "Banque islamique de développement"],
] + CFG["scoring"]["extra_donor_names"]


def fold(text):
    """Drop accents and normalise apostrophes; keep case."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.replace("’", "'").replace("‘", "'")


def _is_acronym(name):
    letters = re.sub(r"[^A-Za-z]", "", name)
    return 2 <= len(letters) <= 6 and sum(ch.isupper() for ch in letters) >= 2 and " " not in name.strip()


def _present(name, text_cased, text_lower):
    name = fold(name).strip()
    if not name:
        return False
    if _is_acronym(name):
        return re.search(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", text_cased) is not None
    return re.search(rf"(?<![a-z]){re.escape(name.lower())}(?![a-z])", text_lower) is not None


def _group(donor_cased, donor_lower):
    names = set()
    for group in ALIASES:
        if any(_present(n, donor_cased, donor_lower) for n in group):
            names.update(group)
    return names


def found(donor, *texts):
    """True if the donor, a translation or an acronym of it appears in any of the texts."""
    text_cased = fold(" ".join(t or "" for t in texts))
    text_lower = text_cased.lower()
    donor_cased = fold(donor)
    donor_lower = donor_cased.lower()

    words = re.findall(r"[a-z]{4,}", donor_lower)
    if any(w in text_lower for w in words):
        return True

    acronyms = set(re.findall(r"\b[A-Z][A-Za-z]{1,5}\b", donor_cased))
    acronyms = {a for a in acronyms if _is_acronym(a)}
    initials = "".join(w[0] for w in re.findall(r"\b[A-Z][a-z]+", donor_cased))
    if len(initials) >= 2:
        acronyms.add(initials)
    if any(_present(a, text_cased, text_lower) for a in acronyms):
        return True

    return any(_present(n, text_cased, text_lower) for n in _group(donor_cased, donor_lower))
