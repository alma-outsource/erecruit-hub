"""Static Erecruit reference data shared by every tool.

IDs are identical on the Outsource and Crewforce entities (one shared database).
Large, frequently-edited tables (owners, states, position tables) live in
data/lookups/*.xlsx and are loaded by :mod:`erecruit_hub.lookups` instead.

Layer: bottom (next to settings); pure constants and tiny helpers, no I/O. Keys of the name -> ID maps
are lower-case so services can match free text from spreadsheets after lower-casing it.
"""
from __future__ import annotations

# ---------------------------------------------------------------------------
# Entities (COMPANY.OwnerEntityID)
# ---------------------------------------------------------------------------
ENTITY_BY_GUID = {
    "C3309135-5E23-4ABF-8170-9520DE61DA62": "Outsource",
    "5ECA2E6B-C7F9-418F-BEF0-7A5CA28106B6": "Crewforce",
    "1F02FA86-19A9-4ECA-BE9F-35442A4D1608": "Skyhawk?",   # "?" = not confirmed which entity this is
}


def entity_name(guid: str | None) -> str:
    """Display name for an entity GUID; unknown GUIDs are returned unchanged."""
    if not guid:
        return ""
    return ENTITY_BY_GUID.get(str(guid).strip().upper(), str(guid))


def normalize_entity(value) -> str:
    """Map free text (OrgName / Entity column) to Outsource | Crewforce | ''."""
    v = str(value or "").strip().lower()
    if not v:
        return ""
    if "crew" in v:
        return "Crewforce"
    if "outsource" in v or v in {"os", "osi"}:
        return "Outsource"
    if "sky" in v:
        return "Skyhawk?"
    return ""


# ID -> label maps, used to show readable values in reports.
COMPANY_STATUS = {
    0: "Unknown", 129: "D&B - In Process", 130: "Qualified", 131: "New Lead",
    132: "Customer", 133: "National Client", 134: "Inactive", 135: "Searching",
    136: "Unqualified", 137: "Credit Hold", 139: "Credit Warning",
    140: "Do Not Service", 142: "Active", 143: "Office Closed",
    144: "Credit Approved", 145: "Lost Billing",
}
COMPANY_TYPE = {17: "Prospect", 14: "Client"}

# Communications
ABOUT_TYPE = {2: "Contact", 6: "Candidate?"}
COMM_TYPE = {100: "Work", 103: "Mobile", 105: "Other phone", 200: "Email", 300: "Website"}

# ---------------------------------------------------------------------------
# Lookup IDs (same on Outsource and Crewforce)
# ---------------------------------------------------------------------------
# Name -> ID maps. Several names may share an ID (aliases such as "hr"); the UI hides the aliases.
CONTACT_TYPES = {
    "adversary": 7, "decision maker": 8, "gatekeeper": 9, "hiring manager": 10,
    "human resources": 11, "hr": 11, "influencer": 12, "procurement": 14,
    "a/p": 16, "ap": 16, "time approver": 17, "field supervisor": 19, "sales": 20,
}
COMPANY_SOURCES = {
    "google search": 138, "google": 138, "news": 199, "linkedin - search": 241,
    "linkedin": 241, "national account": 250, "outsource website": 253,
    "contractor directory": 276, "job posting": 277, "from the road": 281,
    "marketing": 316, "candidate reference": 320, "zoominfo": 322,
    "trade show / association event": 331, "trade show": 331,
    "association event": 331, "referral - field employee": 332,
    "referral - client/prospect": 333,
}
INDUSTRIES = {
    "audio visual": 83, "av": 83, "carrier": 84, "central office": 85, "civil": 86,
    "comm": 87, "communications": 87, "consultant/engineering": 88, "das": 89,
    "data center": 90, "electrical": 91, "end user": 92, "fire alarm": 93,
    "hvac/r": 94, "hvac": 94, "wireless integration": 95, "oem": 96,
    "payrolling": 97, "security": 99, "solar": 101, "tower": 104,
    "information technology": 107, "it": 107, "general contractor": 108,
    "gc": 108, "plumbing": 109, "carpentry": 110, "painting": 111,
    "controls": 112, "drywall": 113,
}
TAGS = {
    "isc east 2026": 6452, "isc west 2026": 6152, "isc east 2025": 5913,
    "isc west 2025": 5666, "iec spark 2026": 6428, "iec spark 2025": 5858,
    "bicsi winter 2026": 6085, "abc convention 2026": 6153, "esx 2026": 6237,
    "prefab show 2026": 6280, "bicsi beyond 2026": 6357, "abc member": 6245,
}
# Short built-in owner list. The full table is data/lookups/Table of Owner IDs.xlsx (lookups.owners()).
OWNERS = {
    "Chris Hubbard": 70, "Casey Merriman": 103, "Jonathan Hawkins": 473,
    "Conor Wellott": 584, "Stephen Pelaez": 639, "Brad Cook": 687,
    "Nick Vizcaino": 919, "Chris Cho": 956, "Marcus Dortch": 977,
    "Dylan Tovani": 1027, "Monet Fajardo": 1030, "Brandon Underwood": 1051,
    "Elliot Bier": 1066, "Sean Vasser": 1076, "Jason Talsky Wiegand": 1122,
}
OWNER_BY_ID = {v: k for k, v in OWNERS.items()}
OWNER_PLACEHOLDER = "FILL_OWNER"   # written into load-ready files where a person must choose the owner

# National chains: any match is Review, never auto-Exists/New.
NATIONAL_CHAINS = [
    "johnson controls", "pavion", "securitas", "facility solutions group",
    "fsg", "pye barker", "convergint", "adt", "siemens", "allied universal",
    "honeywell", "stanley", "rosendin", "cupertino electric", "mmr",
    "bluewater", "ies", "comfort systems", "emcor", "turner", "skanska",
]

# Webmail domains say nothing about the company, so they are not used to match a contact to a company.
FREE_EMAIL_DOMAINS = {
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com",
    "icloud.com", "me.com", "msn.com", "live.com", "comcast.net",
    "verizon.net", "att.net", "sbcglobal.net", "protonmail.com", "ymail.com",
    "bellsouth.net", "cox.net", "charter.net", "optonline.net",
}

# Contact first-name variants (both directions are checked)
NICKNAMES = {
    "alexander": ["alex", "al", "xander"], "albert": ["al", "bert"],
    "andrew": ["andy", "drew"], "anthony": ["tony", "ant"],
    "benjamin": ["ben", "benny"], "bradley": ["brad"], "charles": ["chuck", "charlie", "chas"],
    "christopher": ["chris", "kris", "topher"], "christian": ["chris"],
    "christine": ["chris", "chrissy", "tina"], "daniel": ["dan", "danny"],
    "david": ["dave", "davey"], "donald": ["don", "donnie"], "douglas": ["doug"],
    "edward": ["ed", "eddie", "ted", "ned"], "elizabeth": ["liz", "beth", "betty", "eliza", "lisa"],
    "eric": ["erick", "erik", "rick"], "frederick": ["fred", "freddie", "rick"],
    "gerald": ["jerry", "gerry"], "gregory": ["greg"], "jacob": ["jake"],
    "james": ["jim", "jimmy", "jamie"], "jeffrey": ["jeff"], "jennifer": ["jen", "jenny"],
    "jonathan": ["jon", "john", "jonny"], "john": ["jack", "johnny", "jon"],
    "joseph": ["joe", "joey"], "joshua": ["josh"], "katherine": ["kate", "kathy", "katie", "kat"],
    "kenneth": ["ken", "kenny"], "lawrence": ["larry"], "leonard": ["len", "leo", "lenny"],
    "margaret": ["maggie", "meg", "peggy"], "matthew": ["matt"], "michael": ["mike", "mikey", "mick"],
    "nicholas": ["nick", "nicky"], "patrick": ["pat", "patty"], "patricia": ["pat", "trish", "patty"],
    "peter": ["pete"], "philip": ["phil"], "phillip": ["phil"], "raymond": ["ray"],
    "rebecca": ["becky", "becca"], "richard": ["rick", "rich", "dick", "ricky", "richie"],
    "robert": ["rob", "bob", "bobby", "robbie", "bert"], "roderick": ["rod", "rick"],
    "ronald": ["ron", "ronnie"], "samuel": ["sam", "sammy"], "stephen": ["steve", "steven"],
    "steven": ["steve", "stephen"], "susan": ["sue", "suzy"], "theodore": ["ted", "teddy", "theo"],
    "thomas": ["tom", "tommy"], "timothy": ["tim", "timmy"], "victoria": ["vicky", "tori"],
    "vincent": ["vince", "vinny"], "walter": ["walt"], "william": ["will", "bill", "billy", "willie", "liam"],
    "zachary": ["zach", "zack"], "ricky": ["rick", "richard"], "frank": ["francis", "frankie"],
    "francis": ["frank", "fran"], "gabriel": ["gabe"], "harold": ["harry", "hal"],
    "henry": ["hank", "harry"], "jerome": ["jerry"], "joel": ["joe"], "louis": ["lou"],
    "mitchell": ["mitch"], "nathan": ["nate"], "nathaniel": ["nate", "nat"],
    "randall": ["randy"], "russell": ["russ"], "salvatore": ["sal"], "stanley": ["stan"],
    "terrence": ["terry"], "abraham": ["abe"], "allen": ["al"], "alan": ["al"],
    "dominic": ["dom"], "maximilian": ["max"], "maxwell": ["max"],
}

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii",
    "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "PR": "Puerto Rico",
}
STATE_CODE_BY_NAME = {v.lower(): k for k, v in US_STATES.items()}
# Codes and names mixed in one set, so either form in a "State" column is recognised as Canadian.
CANADA_PROVINCES = {
    "AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT",
    "alberta", "british columbia", "manitoba", "new brunswick", "newfoundland",
    "nova scotia", "ontario", "prince edward island", "quebec", "saskatchewan", "yukon",
}

# SQL batching
SQL_CHUNK_SIZE = 250   # search values per query in the SQL duplicate engine, to keep statements small


def state_full_name(code: str) -> str:
    """'NY' -> 'New York' (what the company loader expects)."""
    return US_STATES.get((code or "").upper(), code or "")


# ---------------------------------------------------------------------------
# Additions for the unified hub
# ---------------------------------------------------------------------------
# Lower-case entity key (as used in the UI/CLI) -> GUID that QuickSearch needs in its URL and login.
ENTITY_GUIDS = {
    "outsource": "c3309135-5e23-4abf-8170-9520de61da62",
    "crewforce": "5eca2e6b-c7f9-418f-bef0-7a5ca28106b6",
    "skyhawk": "1f02fa86-19a9-4eca-be9f-35442a4d1608",
}
CONTACT_STATUS = {0: "Unknown", 3: "Active", 131: "Inactive"}
CONTACT_SOURCES = {
    "company website": 124, "linkedin - search": 241, "contractor directory": 276,
    "zoominfo": 322, "trade show / association event": 331, "referral - client/prospect": 333,
}

# Communication / address / owner constants used by the loaders
# The values below are Erecruit IDs copied from the legacy scripts; changing them changes what is written.
COMM_WORK, COMM_MOBILE, COMM_EMAIL, COMM_WEBSITE = 100, 103, 200, 300
ADDRESS_TYPE_ID = 400
COUNTRY_USA = 220
OWNER_ADDITIONAL_TYPE_ID = 14
DEFAULT_SOURCE_ID = 322          # ZoomInfo
DEFAULT_COMPANY_STATUS_ID = 136  # Unqualified
DEFAULT_CONTACT_STATUS_ID = 3    # Active (Workflow 2.0 also enforces this)
INVOICE_MODE_ID = 2
AUDIT_NOTE = "Added via API"          # company phone/website
CONTACT_AUDIT_NOTE = "Added By API"  # contact phone/email (what the old loaders wrote)
FACILITY_TYPE_FIELD_ID = 2162
POSITION_STATUS_ID = 3
