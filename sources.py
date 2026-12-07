"""Read public job boards and keep the employer's posting identifier."""

from dataclasses import dataclass, field, replace
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
from http.cookiejar import CookieJar
import json
import re
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener
from xml.etree import ElementTree

SMART = "api.smartrecruiters.com"
UNIGE = "jobs.unige.ch"
EPFL = "careers.epfl.ch"
SDSC_URL = "https://datascience.ch/careers"
CSEM = "www.csem.ch"
CSEM_URL = f"https://{CSEM}/fr/emplois/"
VAUDOISE = "www.vaudoise.ch"
VAUDOISE_JOBS = "vaudoise.softgarden.io"
VAUDOISE_URL = f"https://{VAUDOISE}/fr/carrieres/postes-disponibles"
UNINE = "recruitingapp-3040.umantis.com"
UNINE_URL = f"https://{UNINE}/Jobs/3?lang=fre&CompanyID=32&Reset=G&DesignID=10012"
BCGE = "jobs.bcge.ch"
BCGE_URL = f"https://{BCGE}/en"
SIB = "apply.refline.ch"
SIB_URL = f"https://{SIB}/499599/search.html"
SICPA = "jobs.sicpa.com"
SICPA_URL = f"https://{SICPA}/go/Offres/4237701/?locale=fr_FR"
GIVAUDAN = "careers.givaudan.com"
GIVAUDAN_URL = f"https://{GIVAUDAN}/global/en/search-results"
BIOPOLE = "www.biopole.ch"
BIOPOLE_URL = f"https://{BIOPOLE}/biopole/biopole-careers/jobs/"
PG = "www.pgcareers.com"
PG_URL = f"https://{PG}/global/en/locations/switzerland"
TOTAL = "jobs.totalenergies.com"
TOTAL_URL = f"https://{TOTAL}/en_US/careers/SearchJobs?search=Switzerland"
TALENDO = "talendo.ch"
TALENDO_URL = f"https://{TALENDO}/en/jobs"
TALENDO_REGIONS = ("92", "104", "86", "105")
ST = "stmicroelectronics.eightfold.ai"
ST_DOMAIN = "stmicroelectronics.com"
CARGILL_URL = "https://careers.cargill.com/en/location/switzerland-jobs/23251/2658434/2/1"
LOREAL_URL = "https://careers.loreal.com/en/location/switzerland-jobs/3456/2658434/2"
BD_URL = "https://jobs.bd.com/en/location/suiza-jobs/159/2658434/2"
JTI = "jobs.jti.com"
JTI_URL = f"https://{JTI}/search/?q=&locationsearch=Switzerland"
BUNGE = "jobs.bunge.com"
BUNGE_URL = f"https://{BUNGE}/search/?q=&locationsearch=Switzerland"
NESTLE = "jobdetails.nestle.com"
NESTLE_URL = f"https://{NESTLE}/search/?q=&locationsearch=Switzerland"
ICRC = "careers.icrc.org"
ICRC_URL = f"https://{ICRC}/go/HQ-Opportunities/8821401/"
ICRC_FEED = f"https://{ICRC}/services/rss/category/?catid=8821401"
LABCORP = "careers.labcorp.com"
LABCORP_URL = f"https://{LABCORP}/jobs"
CHUV = "recrutement.chuv.ch"
TAKEDA_URL = "https://jobs.takeda.com/location/switzerland-jobs/1113/2658434/2/open"
EY = "careers.ey.com"
EY_URL = f"https://{EY}/ey/search/?q=&locationsearch=Switzerland"
SWISS_RE = "careers.swissre.com"
SWISS_RE_URL = f"https://{SWISS_RE}/search/?q=&locationsearch=Switzerland"
SANOFI_URL = "https://jobs.sanofi.com/en/location/switzerland-jobs/2649/2658434/2"
EXPEDIA = "careers.expediagroup.com"
SITA = "careers.sita.aero"
MSCI = "careers.msci.com"
MSCI_APP = "RVMOB42DFH"
MSCI_SEARCH = f"{MSCI_APP.lower()}-dsn.algolia.net"
GREENHOUSE = "boards-api.greenhouse.io"
CAPCO_URL = f"https://{GREENHOUSE}/v1/boards/capco/jobs"
ORACLE = "iaaras.fa.ocs.oraclecloud.com"
ELCA_SITE = "CX_1"
ELCA_API = f"https://{ORACLE}/hcmRestApi/resources/11.13.18.05"
TRAFIGURA = "trafigura.wd3.myworkdayjobs.com"
LOMBARD_ODIER = "lombardodier.wd3.myworkdayjobs.com"
TEMENOS = "temenos.wd103.myworkdayjobs.com"
LSEG = "lseg.wd3.myworkdayjobs.com"
RICHEMONT = "richemont.wd3.myworkdayjobs.com"
CATERPILLAR = "cat.wd5.myworkdayjobs.com"
FERRING = "ferring.wd3.myworkdayjobs.com"
GUNVOR = "gunvor.wd3.myworkdayjobs.com"
SWISSCOM = "swisscom.wd103.myworkdayjobs.com"
MERCK = "careers.emdgroup.com"
PMI = "join.pmicareers.com"
MSC_CSOD = "msc.csod.com"
MSC_CSOD_API = "uk.api.csod.com"
MSC_CRUISES = "careers.msccruises.com"
PEPSICO = "www.pepsicojobs.com"
JPMORGAN = "jpmc.fa.oraclecloud.com"
ORACLE_CORP = "eeho.fa.us2.oraclecloud.com"
CHUBB = "fa-ewgu-saasfaprod1.fa.ocs.oraclecloud.com"
UBP = "iaadtu.fa.ocs.oraclecloud.eu"
ETATVAUD = "fa-ewrg-saasfaeuraprod1.fa.ocs.oraclecloud.com"
EA = "jobs.ea.com"
DELOITTE = "apply.deloitte.ch"
DELOITTE_URL = f"https://{DELOITTE}/CHCareers/SearchJobs"
ROLEX = "www.carrieres-rolex.com"
ROLEX_URL = f"https://{ROLEX}/Rolex/search/?q=&locationsearch=Switzerland"
WORKABLE = "apply.workable.com"
DSM_FIRMENICH = "jobs.dsm-firmenich.com"
DSM_FIRMENICH_DOMAIN = "dsm-firmenich.com"
BMS = "jobs.bms.com"
BMS_DOMAIN = "bms.com"
BNPPARIBAS = "www.bnpparibas.ch"
BNPPARIBAS_URLS = (
    f"https://{BNPPARIBAS}/en/join-us/vacancies/",
    f"https://{BNPPARIBAS}/fr/carriere-decouvrez-toutes-les-opportunites-chez-bnp-paribas-en-suisse/toutes-les-offres/",
    f"https://{BNPPARIBAS}/de/schliessen-sie-sich-uns-an/alle-stellenangebote-anzeigen/",
)
JOBROOM = "www.job-room.ch"
EPFLIP = "www.epfl-innovationpark.ch"
JSEEK = "jseek.co"
MYSCIENCE = "www.myscience.ch"
MYSCIENCE_FEED = f"https://{MYSCIENCE}/jobs/rss"
SWISSAIJOB = "swissaijob.ch"
SWISSAIJOB_SITEMAP = f"https://{SWISSAIJOB}/sitemap.xml"
SWISSAIJOB_CITY_PAGES = (("geneva", "Geneva, CH"), ("lausanne", "Lausanne, CH"))
SWISSAIJOB_ROMANDIE_SLUGS = (
    "geneva", "geneve", "lausanne", "nyon", "gland", "morges", "vevey", "corsier",
    "rolle", "aubonne", "etoy", "neuchatel", "boudry", "renens", "ecublens",
    "pully", "prilly", "meyrin", "vernier", "carouge", "lancy", "plan-les-ouates",
    "saint-prex", "st-prex", "vaud", "montreux", "crissier", "epalinges",
    "satigny", "versoix", "bussigny", "chavannes",
)
BCV = "jobs.bcv.ch"
UBS = "jobs.ubs.com"
UBS_PARTNER = "25008"
UBS_SITES = ("5155", "5012")
PICTET = "career012.successfactors.eu"
PICTET_COMPANY = "banquepict"
WORKDAY_SWITZERLAND = "187134fccb084a0ea9b4b95f23890dbe"
WORKDAY_SOURCES = {"trafigura", "lombardodier", "temenos", "lseg", "richemont", "caterpillar",
                   "ferring", "gunvor", "swisscom"}
ORACLE_SOURCES = {"elca", "jpmorgan", "oracle", "chubb", "ubp", "etatvaud"}
PHENOM_WIDGET_SOURCES = {"merck", "msccruises", "pmi"}
GREENHOUSE_SOURCES = {"capco", "proton"}
WORKABLE_SOURCES = {"unit8", "visium"}
PCSX_SOURCES = {"dsmfirmenich", "bms"}
WORKDAY_SWISS_CITIES = (
    "switzerland", "suisse", "schweiz", "svizzera", "geneva", "geneve", "genève",
    "lausanne", "zurich", "zürich", "basel", "bale", "bâle", "bern", "berne",
    "zug", "neuchatel", "neuchâtel", "gland", "nyon", "morges", "vevey", "corsier-sur-vevey",
    "fribourg", "lugano", "winterthur", "st. gallen", "boudry", "meyrin", "vernier",
    "st-prex", "saint-prex", "aubonne", "etoy",
)
EPFL_CATEGORIES = ("Admin_Technical-Staff/504474", "Personnel-Scientifique/504674")
PUBLIC_HOSTS = {SMART, UNIGE, EPFL, "datascience.ch", CSEM, VAUDOISE, VAUDOISE_JOBS, UNINE,
                BCGE, SIB, SICPA, GIVAUDAN, BIOPOLE, PG, TOTAL, TALENDO, ST, JTI, BUNGE, NESTLE, ICRC, LABCORP,
                "careers.cargill.com", "careers.loreal.com", "jobs.bd.com", CHUV, "jobs.takeda.com", EY,
                SWISS_RE, "jobs.sanofi.com", EXPEDIA, SITA, MSCI, MSCI_SEARCH, GREENHOUSE, ORACLE,
                TRAFIGURA, LOMBARD_ODIER, TEMENOS, LSEG, RICHEMONT, CATERPILLAR,
                FERRING, GUNVOR, SWISSCOM, MERCK, PMI, MSC_CSOD, MSC_CSOD_API, MSC_CRUISES, PEPSICO,
                JPMORGAN, ORACLE_CORP, CHUBB, UBP, ETATVAUD, EA, DELOITTE, ROLEX, WORKABLE,
                DSM_FIRMENICH, BMS, BNPPARIBAS, JOBROOM, EPFLIP, JSEEK, MYSCIENCE, SWISSAIJOB,
                BCV, UBS, PICTET}
GEM_SOURCES = {"swissquote", "givaudan", "sicpa", "ldc", "sgs", "pg", "totalenergies",
               "st", "cargill", "loreal", "bd", "jti", "bunge", "labcorp", "expedia", "trafigura",
               "sanofi", "sita", "msci", "temenos", "lseg", "richemont", "pictet",
               "dsmfirmenich", "caterpillar", "bnpparibas",
               "merck", "msc", "msccruises", "ferring", "gunvor",
               "pepsico", "nielseniq", "jpmorgan", "oracle", "chubb", "ea"}
SMART_SOURCES = {"swissquote", "ldc", "sgs", "cern", "hug", "mirabaud", "swissmedical",
                 "vitol", "talan", "nexthink", "sopra", "nielseniq"}
RADANCY_SOURCES = {"cargill", "loreal", "bd", "takeda", "sanofi"}
SMART_URL = f"https://{SMART}/v1/companies/swissquote/postings"
UNIGE_URL = f"https://{UNIGE}/utf8/ic_job_feeds.feed_engine?" + urlencode({
    "p_web_site_id": 1, "p_published_to": "WWW", "p_language": "DEFAULT",
    "p_direct": "Y", "p_format": "MOBILE", "p_search": "",
})
CHUV_URL = f"https://{CHUV}/utf8/ic_job_feeds.feed_engine?" + urlencode({
    "p_web_site_id": 5352, "p_published_to": "WWW", "p_language": "DEFAULT",
    "p_direct": "Y", "p_format": "MOBILE", "p_search": "",
})


@dataclass(frozen=True)
class Posting:
    source: str
    posting_id: str
    title: str
    employer: str
    location: str
    url: str
    detail_url: str
    kind: str = ""
    work_type: str = ""
    body: str = ""
    revision: str = ""


class Text(HTMLParser):
    """Keep label/value blocks on separate lines, including in the UniGE HTML."""
    blocks = {"p", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "div", "td", "tr", "dt", "dd"}
    hidden = {"script", "style"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chunks = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.hidden:
            self.skip += 1
        if not self.skip and tag in self.blocks:
            self.chunks.append("\n")

    def handle_endtag(self, tag):
        if tag in self.hidden:
            self.skip = max(0, self.skip - 1)
        if not self.skip and tag in self.blocks:
            self.chunks.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.chunks.append(data)


def plain(markup):
    parser = Text()
    parser.feed(markup or "")
    return "\n".join(sent for line in "".join(parser.chunks).splitlines()
                     if (sent := " ".join(line.split())))


@dataclass
class Element:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list = field(default_factory=list)

    def elements(self, *, tag=None, css=None):
        if (tag is None or self.tag == tag) and (css is None or css in self.attrs.get("class", "").split()):
            yield self
        for child in self.children:
            if isinstance(child, Element):
                yield from child.elements(tag=tag, css=css)

    def text(self):
        if self.tag in {"script", "style", "svg"}:
            return ""
        raw = "".join(child.text() if isinstance(child, Element) else child for child in self.children)
        return f"\n{raw}\n" if self.tag in Text.blocks or self.tag in {"h5", "h6", "section", "article"} else raw


class Markup(HTMLParser):
    void = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self, markup):
        super().__init__(convert_charrefs=True)
        self.root = Element("document")
        self.stack = [self.root]
        self.feed(markup)

    def handle_starttag(self, tag, attrs):
        current = Element(tag, {k: v or "" for k, v in attrs})
        self.stack[-1].children.append(current)
        if tag not in self.void:
            self.stack.append(current)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.void:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def lines(element):
    return "\n".join(line for row in element.text().splitlines() if (line := " ".join(row.split())))


def schema_postings(root):
    def postings(item):
        if isinstance(item, dict):
            if item.get("@type") == "JobPosting":
                yield item
            for child in item.values():
                yield from postings(child)
        elif isinstance(item, list):
            for child in item:
                yield from postings(child)

    for script in root.elements(tag="script"):
        if script.attrs.get("type") == "application/ld+json":
            yield from postings(json.loads("".join(x for x in script.children if isinstance(x, str))))


def job_location(item, *, include_all=False, swiss_only=False):
    locations = item.get("jobLocation") or []
    if isinstance(locations, dict):
        locations = [locations]
    result = []
    for place in locations if include_all else locations[:1]:
        address = place.get("address") or {}
        country = address.get("addressCountry")
        if isinstance(country, dict):
            country = country.get("name")
        if swiss_only and str(country or "").casefold() not in {"ch", "switzerland", "suisse", "schweiz"}:
            continue
        if label := ", ".join(x for x in (address.get("addressLocality"), country) if x):
            result.append(label)
    return " / ".join(dict.fromkeys(result))


class PublicClient:
    def __init__(self, *, timeout=15):
        self.last_request = {}
        self.timeout = timeout
        self._guard = Lock()
        self._host_locks = {}
        self._openers = {}
        self._jars = {}

    def _host_resources(self, hostname):
        with self._guard:
            lock = self._host_locks.get(hostname)
            if lock is None:
                lock = Lock()
                self._host_locks[hostname] = lock
            opener = self._openers.get(hostname)
            if opener is None:
                jar = CookieJar()
                self._jars[hostname] = jar
                opener = build_opener(HTTPCookieProcessor(jar))
                self._openers[hostname] = opener
            return lock, opener

    def cookie(self, hostname, name):
        with self._guard:
            jar = self._jars.get(hostname)
            if jar is None:
                return ""
            return next((c.value for c in jar if c.name == name), "")

    def _open(self, url, *, json_body=None, raw_body=None, request_headers=None):
        address = urlsplit(url)
        if address.scheme != "https" or address.hostname not in PUBLIC_HOSTS:
            raise ValueError("Unrecognised public feed")
        lock, opener = self._host_resources(address.hostname)
        if address.hostname.endswith(".wd5.myworkdayjobs.com"):
            min_gap = 2.0
        elif address.hostname.endswith(".myworkdayjobs.com"):
            min_gap = 1.0
        else:
            min_gap = 0.3
        headers = {"User-Agent": "PersonalJobSearch/0.1 (public career boards)", **(request_headers or {})}
        data = None
        if json_body is not None:
            headers.update({"Content-Type": "application/json", "Accept": "application/json"})
            data = json.dumps(json_body).encode("utf-8")
        elif raw_body is not None:
            data = raw_body if isinstance(raw_body, bytes) else str(raw_body).encode("utf-8")
        elif address.hostname.endswith(".myworkdayjobs.com") and "/wday/cxs/" in address.path:
            headers.setdefault("Accept", "application/json")
        for attempt in range(3):
            with lock:
                sleep(max(0, min_gap - (monotonic() - self.last_request.get(address.hostname, 0))))
                self.last_request[address.hostname] = monotonic()
                request = Request(url, data=data, headers=headers)
                try:
                    return opener.open(request, timeout=self.timeout)
                except HTTPError as err:
                    if err.code not in {429, 500, 502, 503, 504} or attempt == 2:
                        raise
                    retry_after = err.headers.get("Retry-After")
                    delay = min(10.0, float(retry_after)) if retry_after and retry_after.isdigit() else 2.5 * (attempt + 1)
                    sleep(delay)

    def get(self, url, *, json_body=None, raw_body=None, request_headers=None):
        with self._open(url, json_body=json_body, raw_body=raw_body, request_headers=request_headers) as response:
            return response.read().decode(response.headers.get_content_charset() or "utf-8", errors="replace")

    def get_pdf(self, url):
        limit = 8 * 1024 * 1024
        with self._open(url, request_headers={"Accept": "application/pdf"}) as response:
            if urlsplit(response.url).hostname != urlsplit(url).hostname:
                raise ValueError("Document link redirects to a different host.")
            data = response.read(limit + 1)
        if len(data) > limit or not data.startswith(b"%PDF-"):
            raise ValueError("Expected a PDF file up to 8 MB.")
        return data


def smart_postings(client, source, company, employer, country=""):
    base = f"https://{SMART}/v1/companies/{company.lower()}/postings"
    offset = 0
    total = None
    seen = set()
    while total is None or offset < total:
        params = {"limit": 100, "offset": offset}
        if country:
            params = {"country": country, **params}
        data = json.loads(client.get(f"{base}?{urlencode(params)}"))
        count = int(data["totalFound"])
        if total is not None and total != count:
            raise ValueError("SmartRecruiters result count changed during pagination")
        total = count
        rows = data["content"]
        if (not rows and offset < total) or offset + len(rows) > total:
            raise ValueError("SmartRecruiters page does not match the reported total")
        for row in rows:
            posting_id = str(row["id"])
            if not re.fullmatch(r"[A-Za-z0-9-]+", posting_id) or posting_id in seen:
                raise ValueError("Unexpected SmartRecruiters posting ID")
            place = row.get("location") or {}
            if country and place.get("country", "").casefold() != country:
                raise ValueError("SmartRecruiters result does not match the requested country")
            seen.add(posting_id)
            location = ", ".join(place[k] for k in ("city", "country") if place.get(k))
            yield Posting(source, posting_id, row["name"], employer, location,
                          f"https://jobs.smartrecruiters.com/{company}/{posting_id}",
                          f"{base}/{posting_id}",
                          (row.get("experienceLevel") or {}).get("label", ""),
                          (row.get("typeOfEmployment") or {}).get("label", ""),
                          revision=row.get("releasedDate") or "")
        offset += len(rows)


def swissquote(client):
    yield from smart_postings(client, "swissquote", "Swissquote", "Swissquote")


def ldc(client):
    yield from smart_postings(client, "ldc", "LouisDreyfusCompany", "Louis Dreyfus Company", "ch")


def sgs(client):
    yield from smart_postings(client, "sgs", "SGS", "SGS", "ch")


def cern(client):
    yield from smart_postings(client, "cern", "CERN", "CERN", "ch")


def hug(client):
    yield from smart_postings(client, "hug", "HUG", "Hôpitaux universitaires de Genève", "ch")


def mirabaud(client):
    yield from smart_postings(client, "mirabaud", "MirabaudCieSA", "Mirabaud", "ch")


def swissmedical(client):
    yield from smart_postings(client, "swissmedical", "SwissMedicalNetwork1", "Swiss Medical Network", "ch")


def vitol(client):
    yield from smart_postings(client, "vitol", "Vitol", "Vitol", "ch")


def talan(client):
    yield from smart_postings(client, "talan", "Talan", "Talan", "ch")


def nexthink(client):
    yield from smart_postings(client, "nexthink", "Nexthink", "Nexthink", "ch")


def sopra(client):
    yield from smart_postings(client, "sopra", "SopraSteria1", "Sopra Steria", "ch")


def nielseniq(client):
    yield from smart_postings(client, "nielseniq", "NielsenIQ", "NielsenIQ", "ch")


def unige(client):
    data = json.loads(client.get(UNIGE_URL))
    if len(data["jobs"]) != data["total"]:
        raise ValueError("UniGE feed size differs from its reported total")
    for row in data["jobs"]:
        if row.get("status", "open") != "open":
            continue
        source_url = urlsplit(row["weblink"])
        if source_url.scheme != "https" or source_url.hostname != UNIGE:
            raise ValueError("Unexpected UniGE posting link")
        page_id = parse_qs(source_url.query)["p_web_page_id"][0]
        posting_id = str(row["refno"])
        if not page_id.isdigit() or not posting_id:
            raise ValueError("Unexpected UniGE identifier")
        url = f"https://{UNIGE}/www/wd_portal.show_job?p_web_site_id=1&p_web_page_id={page_id}"
        location = next((x["city"] for x in row.get("locations") or [] if x.get("city")), "Genève")
        yield Posting("unige", posting_id, row["title"], "Université de Genève", location, url, url,
                      revision=row.get("timestamp") or "")


def chuv(client):
    data = json.loads(client.get(CHUV_URL))
    if len(data["jobs"]) != int(data["total"]):
        raise ValueError("CHUV feed size differs from its reported total")
    seen = set()
    for row in data["jobs"]:
        if row["status"] != "open" or row.get("display_in_list") == "N":
            continue
        path = urlsplit(row["weblink"])
        page = re.fullmatch(r"/vacancy/[^/]+-(\d+)\.html", path.path)
        identifier = str(row["refno"] or "").strip()
        if (path.scheme != "https" or path.netloc != CHUV or not page or page[1] != str(row["id"])
                or not identifier or identifier in seen):
            raise ValueError("Unexpected CHUV posting reference or link")
        seen.add(identifier)
        fields = {group["name"]: " / ".join(value["class_val"].strip() for value in group["values"])
                  for group in row["classifications"].values()}
        url = path._replace(query="", fragment="").geturl()
        places = row.get("locations") or []
        location = fields.get("Lieu") or next((place["city"] for place in places if place.get("city")), "")
        yield Posting("chuv", identifier, row["title"], "CHUV", location, url, url,
                      kind=fields.get("Type de contrat", ""), work_type=fields.get("Taux d'activité", ""),
                      revision=row.get("timestamp") or "")


def sap_category(client, base, source, employer):
    start_url = urlsplit(base)
    search_page = start_url.path.endswith("/search/")
    job_prefix = start_url.path.removesuffix("/search/") if search_page else ""
    offset = 0
    seen = set()
    while True:
        address = base
        if offset and search_page:
            params = parse_qs(start_url.query, keep_blank_values=True)
            params["startrow"] = [str(offset)]
            address = start_url._replace(query=urlencode(params, doseq=True)).geturl()
        elif offset:
            address = start_url._replace(path=f"{start_url.path}{offset}/",
                                         query="q=&sortColumn=referencedate&sortDirection=desc").geturl()
        root = Markup(client.get(address)).root
        span = next(root.elements(css="paginationLabel"), None)
        bounds = re.search(r"(?:Results|Résultats)\s+(\d+)\s*[–-]\s*(\d+)\s+(?:of|sur)\s+(\d+)",
                           lines(span)) if span else None
        if not bounds:
            if "There are currently no open positions matching this category" in lines(root):
                return
            raise ValueError(f"{employer} result count not available")
        first, last, total = map(int, bounds.groups())
        if first != offset + 1 or not first <= last <= total:
            raise ValueError(f"{employer} did not advance to the requested page")
        locations = {}
        for row in root.elements(tag="tr"):
            location = next(row.elements(css="jobLocation"), None)
            if location:
                for link in row.elements(tag="a", css="jobTitle-link"):
                    locations[link.attrs.get("href", "")] = lines(location)
        page = {}
        for link in root.elements(tag="a", css="jobTitle-link"):
            href = link.attrs.get("href", "")
            url = urljoin(base, href)
            path = urlsplit(url)
            match = re.fullmatch(rf"{re.escape(job_prefix)}/job/[^/]+/(\d+)/?", path.path)
            if path.scheme != "https" or path.hostname != start_url.hostname or not match:
                raise ValueError(f"Unexpected {employer} posting link")
            page[match[1]] = Posting(source, match[1], " ".join(link.text().split()),
                                      employer, locations.get(href, ""), url, url)
        if len(page) != last - first + 1 or seen.intersection(page):
            raise ValueError(f"{employer} page does not match the published result range")
        seen.update(page)
        yield from page.values()
        if last == total:
            return
        offset = last


def epfl(client):
    seen = set()
    for category in EPFL_CATEGORIES:
        for posting in sap_category(client, f"https://{EPFL}/go/{category}/", "epfl", "EPFL"):
            if posting.posting_id not in seen:
                seen.add(posting.posting_id)
                yield posting


def sdsc(client):
    root = Markup(client.get(SDSC_URL)).root
    group = next(root.elements(css="career9_component"), None)
    if group is None:
        raise ValueError("SDSC career section not found")
    seen = set()
    for card in group.elements(css="career9_accordion"):
        heading = next(card.elements(tag="h3"), None)
        location = next(card.elements(css="career9_title-heading"), None)
        description = next(card.elements(css="career9_item"), None)
        if not heading or not location or not description:
            raise ValueError("SDSC opening is missing its title, location or description")
        title = " ".join(heading.text().split())
        city = " ".join(location.text().split()).removeprefix("Location:").strip()
        body = lines(description)
        apply = next((x.attrs["href"] for x in card.elements(tag="a")
                      if x.attrs.get("href", "").startswith("https://") and "apply" in x.text().casefold()), "")
        if not title or not city or not body:
            raise ValueError("SDSC opening is incomplete")
        stable_id = sha256("\0".join((title, city, apply)).encode()).hexdigest()[:20]
        if stable_id in seen:
            raise ValueError("Duplicate SDSC opening")
        seen.add(stable_id)
        yield Posting("sdsc", stable_id, title, "Swiss Data Science Center", f"{city}, CH", SDSC_URL, "", body=body)
    if not seen and not next(group.elements(css="w-dyn-empty"), None):
        raise ValueError("Unable to verify the SDSC opening list")


def csem(client):
    root = Markup(client.get(CSEM_URL)).root
    entries = list(schema_postings(root))
    locations = {}
    for item in entries:
        title = re.sub(r"\s+", " ", item["title"]).strip()
        locations[title] = "" if title in locations else job_location(item)
    seen = set()
    for link in root.elements(tag="a", css="job-teaser"):
        url = urljoin(CSEM_URL, link.attrs.get("href", ""))
        path = urlsplit(url)
        match = re.fullmatch(r"/fr/emplois/(\d+)/?", path.path)
        if path.scheme != "https" or path.hostname != CSEM or not match:
            raise ValueError("Unexpected CSEM posting link")
        heading = next(link.elements(tag="h3"), None) or next(link.elements(tag="h2"), None)
        if heading is None:
            raise ValueError("CSEM opening has no title")
        title = " ".join(heading.text().split())
        key = match[1]
        if key in seen:
            continue
        seen.add(key)
        yield Posting("csem", key, title, "CSEM", locations.get(title, ""), url, url)
    if not seen or len(seen) != len(entries):
        raise ValueError("CSEM card links do not match the published structured listings")


def vaudoise(client):
    root = Markup(client.get(VAUDOISE_URL)).root
    seen = set()
    for link in root.elements(tag="a", css="link--job-item"):
        url = urljoin(VAUDOISE_URL, link.attrs.get("href", ""))
        path = urlsplit(url)
        match = re.fullmatch(r"/job/(\d+)/?", path.path)
        heading = next(link.elements(tag="h2"), None)
        if path.scheme != "https" or path.hostname != VAUDOISE_JOBS or not match or heading is None:
            raise ValueError("Unexpected Vaudoise posting card")
        if match[1] in seen:
            continue
        fields = {}
        for row in link.elements(tag="tr"):
            cell = tuple(row.elements(tag="td"))
            if len(cell) == 2:
                for icon in cell[0].elements(tag="span"):
                    fields.update({key: lines(cell[1]) for key in icon.attrs.get("class", "").split()})
        city = re.sub(r",\s*[A-Z]{2}$", "", fields.get("va-icon-picto-localisation", ""))
        location = f"{city}, CH" if city else ""
        seen.add(match[1])
        yield Posting("vaudoise", match[1], " ".join(heading.text().split()), "Vaudoise Assurances",
                      location, url, url, fields.get("va-icon-file", ""), fields.get("va-icon-picto-taux-activite", ""))
    if not seen:
        raise ValueError("Vaudoise page did not expose any posting cards")


def unine(client):
    address = UNINE_URL
    offset = 0
    seen = set()
    while True:
        root = Markup(client.get(address)).root
        board = next(root.elements(css="table-as-list"), None)
        if board is None:
            raise ValueError("UniNE recruitment list not found")
        paging = next((entry for entry in board.elements(css="table-as-list__paging-bottom")
                       if "data-pagination-from" in entry.attrs), None)
        if not paging:
            raise ValueError("UniNE pagination metadata not available")
        start = int(paging.attrs["data-pagination-from"])
        end = int(paging.attrs["data-pagination-to"])
        page = {}
        for link in board.elements(tag="a", css="HSTableLinkSubTitle"):
            url = urljoin(address, link.attrs.get("href", ""))
            path = urlsplit(url)
            match = re.fullmatch(r"/Vacancies/(\d+)/Description/\d+/?", path.path)
            if path.scheme != "https" or path.hostname != UNINE or not match:
                raise ValueError("Unexpected UniNE posting link")
            page[match[1]] = Posting("unine", match[1], " ".join(link.text().split()),
                                     "Université de Neuchâtel", "", url, url)
        if start not in {offset + 1, 0} or len(page) != max(0, end - max(1, start) + 1) or seen.intersection(page):
            raise ValueError("UniNE page does not match the published result range")
        yield from page.values()
        seen.update(page)
        if len(page) < int(board.attrs["data-one-item-chunk"]):
            return
        next_path = paging.attrs.get("data-pagination-next-href")
        if not next_path:
            return
        next_page = urlsplit(urljoin(address, next_path))
        if next_page.scheme != "https" or next_page.hostname != UNINE:
            raise ValueError("Unexpected UniNE pagination link")
        query = parse_qs(next_page.query, keep_blank_values=True)
        for key, value in parse_qs(urlsplit(UNINE_URL).query).items():
            if key != "Reset":
                query.setdefault(key, value)
        address = next_page._replace(query=urlencode(query, doseq=True), fragment="").geturl()
        offset = end


def next_props(root):
    script = next((node for node in root.elements(tag="script") if node.attrs.get("id") == "__NEXT_DATA__"), None)
    if script is None:
        raise ValueError("Public page data not found")
    return json.loads("".join(x for x in script.children if isinstance(x, str)))["props"]["pageProps"]


def bcge(client):
    data = next_props(Markup(client.get(BCGE_URL)).root)
    if data.get("maintenanceEnabled"):
        raise ValueError("BCGE career portal is in maintenance")
    seen = set()
    for item in data["offers"]:
        key = str(item["id"])
        url = urljoin(BCGE_URL, item["uri"])
        path = urlsplit(url)
        if (not key.isdigit() or path.scheme != "https" or path.hostname != BCGE
                or not path.path.startswith("/en/our-offers/") or not path.path.rstrip("/").endswith(f"-{key}")):
            raise ValueError("Unexpected BCGE posting link")
        if key in seen:
            raise ValueError("Duplicate in the BCGE published list")
        seen.add(key)
        fields = {v["id"]: v.get("value", "") for v in item.get("information") or ()}
        city = fields.get("lieu-travail")
        yield Posting("bcge", key, item["title"], "BCGE", f"{city}, CH" if city else "",
                      url, url, fields.get("type-contrat", ""), fields.get("taux-occupation", ""))


def sib(client):
    root = Markup(client.get(SIB_URL)).root
    grid = next(root.elements(tag="table", css="searchResult"), None)
    if grid is None:
        raise ValueError("SIB recruitment list not found")
    seen = set()
    for link in grid.elements(tag="a"):
        url = urljoin(SIB_URL, link.attrs.get("href", ""))
        path = urlsplit(url)
        match = re.fullmatch(r"/499599/(\d+)/pub/\d+/index\.html", path.path)
        if path.scheme != "https" or path.hostname != SIB or not match:
            continue
        if match[1] not in seen:
            seen.add(match[1])
            yield Posting("sib", match[1], " ".join(link.text().split()), "SIB Swiss Institute of Bioinformatics", "", url, url)
    if not seen and not re.search(r"no (?:jobs|vacancies|vacant positions|results)", lines(grid), re.I):
        raise ValueError("SIB openings could not be verified")


def sicpa(client):
    for posting in sap_category(client, SICPA_URL, "sicpa", "SICPA"):
        if not posting.location or posting.location.casefold().endswith((", switzerland", ", suisse", ", ch")):
            yield posting


def phenom_page(markup, widget):
    match = re.search(r"\bphApp\.ddo\s*=\s*", markup)
    if not match:
        raise ValueError("Phenom public page data not found")
    return json.JSONDecoder().raw_decode(markup[match.end():])[0][widget]


def phenom_jobs(client, source, employer, base, *, landing=False):
    website = urlsplit(base).hostname
    offset = 0
    total = None
    seen = set()
    stale_pages = 0
    while total is None or offset < total:
        url = base if landing and not offset else base + "?" + urlencode({"from": offset, "s": 1})
        data = phenom_page(client.get(url), "eagerLoadRefineSearch")
        page_total = int(data["totalHits"])
        if total is not None and abs(page_total - total) > 25:
            raise ValueError(f"{employer} result count changed unexpectedly during pagination")
        total = page_total
        items = data["data"]["jobs"]
        if (not items and offset < total) or len(items) + offset > total + 25:
            raise ValueError(f"{employer} search stopped before the published total")
        fresh_on_page = 0
        for item in items:
            key = item["jobSeqNo"]
            if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
                raise ValueError(f"Unexpected {employer} posting identifier")
            if key in seen:
                continue
            seen.add(key)
            fresh_on_page += 1
            swiss_places = [x["location"] for x in item.get("multi_location_array") or ()
                            if (x.get("location") or "").endswith(", Switzerland")]
            if item.get("country") != "Switzerland" and not swiss_places:
                continue
            location = swiss_places[0] if swiss_places else item.get("location", "")
            job_url = f"https://{website}/global/en/job/{key}"
            yield Posting(source, key, item["title"], employer, location, job_url, job_url,
                          work_type=item.get("jobType") or "")
        if items and fresh_on_page == 0:
            stale_pages += 1
            if stale_pages >= 3:
                raise ValueError(f"{employer} pagination stalled on repeated postings")
        else:
            stale_pages = 0
        offset += len(items)


def givaudan(client):
    yield from phenom_jobs(client, "givaudan", "Givaudan", GIVAUDAN_URL)


def pg(client):
    yield from phenom_jobs(client, "pg", "Procter & Gamble", PG_URL, landing=True)


def phenom_widgets_jobs(client, source, employer, host, *, lang, country, path_prefix):
    offset = 0
    total = None
    seen = set()
    size = 50
    while total is None or offset < total:
        payload = {
            "lang": lang,
            "deviceType": "desktop",
            "country": country,
            "pageName": "search-results",
            "ddoKey": "refineSearch",
            "sortBy": "",
            "subsearch": "",
            "from": offset,
            "jobs": True,
            "counts": True,
            "all_fields": ["country", "city", "category", "type"],
            "size": size,
            "clearAll": False,
            "jdsource": "facets",
            "isSliderEnable": False,
            "pageId": "page11",
            "siteType": "external",
            "location": "",
            "keywords": "",
            "global": True,
            "selected_fields": {"country": ["Switzerland"]},
            "locationData": {},
        }
        raw = json.loads(client.get(f"https://{host}/widgets", json_body=payload))
        rs = raw.get("refineSearch")
        if not isinstance(rs, dict) or "totalHits" not in rs:
            raise ValueError(f"{employer} Phenom search response missing refineSearch")
        page_total = int(rs["totalHits"])
        if total is not None and abs(page_total - total) > 25:
            raise ValueError(f"{employer} result count changed unexpectedly during pagination")
        total = page_total
        items = (rs.get("data") or {}).get("jobs") or []
        if not items:
            if total - offset > 10:
                raise ValueError(f"{employer} search stopped before the published total")
            break
        offset += len(items)
        for item in items:
            key = str(item.get("jobSeqNo") or "")
            if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
                raise ValueError(f"Unexpected {employer} posting identifier")
            if key in seen:
                continue
            seen.add(key)
            swiss_places = [x["location"] for x in item.get("multi_location_array") or ()
                            if (x.get("location") or "").endswith(", Switzerland")]
            if item.get("country") != "Switzerland" and not swiss_places:
                continue
            location = swiss_places[0] if swiss_places else (item.get("location") or "Switzerland")
            job_url = f"https://{host}{path_prefix}/job/{key}"
            yield Posting(source, key, (item.get("title") or "").strip(), employer, location, job_url, job_url,
                          work_type=item.get("jobType") or "", revision=str(item.get("postedDate") or ""))


def merck(client):
    yield from phenom_widgets_jobs(client, "merck", "Merck", MERCK,
                                   lang="en_us", country="us", path_prefix="/us/en")


def msccruises(client):
    yield from phenom_widgets_jobs(client, "msccruises", "MSC Cruises", MSC_CRUISES,
                                   lang="en_gb", country="gb", path_prefix="/gb/en")


def pmi(client):
    yield from phenom_widgets_jobs(client, "pmi", "Philip Morris International", PMI,
                                   lang="en_gb", country="gb", path_prefix="/gb/en")


def csod_jobs(client, source, employer, host, api_host, *, site_id, corp, culture_id=2, culture_name="en-GB"):
    home = f"https://{host}/ux/ats/careersite/{site_id}/home"
    html = client.get(home)
    match = re.search(r'"token"\s*:\s*"([^"]+)"', html)
    if not match:
        raise ValueError(f"{employer} Cornerstone guest session token not found")
    headers = {"Authorization": f"Bearer {match.group(1)}", "Referer": home}
    seen = set()
    fetched = 0
    total = None
    page = 1
    size = 25
    while total is None or fetched < total:
        payload = {
            "careerSiteId": site_id,
            "careerSitePageId": site_id,
            "pageNumber": page,
            "pageSize": size,
            "cultureId": culture_id,
            "searchText": "",
            "cultureName": culture_name,
            "states": [],
            "countryCodes": ["CH"],
            "cities": [],
            "placeID": "",
            "radius": None,
            "postingsWithinDays": None,
            "customFieldCheckboxKeys": [],
            "customFieldDropdowns": [],
            "customFieldRadios": [],
        }
        resp = json.loads(client.get(f"https://{api_host}/rec-job-search/external/jobs",
                                     json_body=payload, request_headers=headers))
        data = resp.get("data")
        if resp.get("status") not in (None, "Success") or not isinstance(data, dict):
            raise ValueError(f"{employer} Cornerstone search failed")
        count = int(data.get("totalCount") or 0)
        reqs = data.get("requisitions") or []
        if total is None:
            total = count
        elif abs(count - total) > 10:
            raise ValueError(f"{employer} result count changed unexpectedly during pagination")
        if not reqs:
            if total - fetched > 5:
                raise ValueError(f"{employer} search stopped before the published total")
            break
        fetched += len(reqs)
        for req in reqs:
            ref = str(req.get("requisitionId") or "")
            title = (req.get("displayJobTitle") or "").strip()
            if not ref.isdigit() or not title:
                raise ValueError(f"Unexpected {employer} posting identifier or title")
            if ref in seen:
                continue
            seen.add(ref)
            locs = [f"{loc['city']}, CH" if loc.get("city") else "Switzerland"
                    for loc in req.get("locations") or ()
                    if (loc.get("country") or "").upper() in {"CH", "SWITZERLAND", ""}]
            if not locs:
                continue
            body = plain(req.get("externalDescription") or "")
            url = f"https://{host}/ux/ats/careersite/{site_id}/home/requisition/{ref}?c={corp}"
            yield Posting(source, ref, title, employer, " / ".join(dict.fromkeys(locs)), url, "",
                          body=body, revision=str(req.get("postingEffectiveDate") or ""))
        page += 1


def msc(client):
    yield from csod_jobs(client, "msc", "MSC", MSC_CSOD, MSC_CSOD_API, site_id=4, corp="msc")


def biopole(client):
    root = Markup(client.get(BIOPOLE_URL)).root
    unique = {}
    for link in root.elements(tag="a"):
        url = urljoin(BIOPOLE_URL, link.attrs.get("href", ""))
        path = urlsplit(url)
        match = re.fullmatch(r"/jobs/([a-z0-9-]+)/?", path.path)
        if path.scheme != "https" or path.hostname != BIOPOLE or not match:
            continue
        title = " ".join(link.text().split())
        if title:
            unique[match[1]] = Posting("biopole", match[1], title, "Biopôle", "", url, url)
    if not unique:
        raise ValueError("Biopôle job links could not be verified")
    yield from unique.values()


def totalenergies(client):
    address = TOTAL_URL
    seen = set()
    offset = 0
    while True:
        root = Markup(client.get(address)).root
        cards = list(root.elements(css="article--result"))
        if not cards:
            if not offset and "no job openings" in lines(root).casefold():
                return
            raise ValueError("TotalEnergies search did not expose job cards")
        for card in cards:
            links = [(link.attrs.get("href", ""), " ".join(link.text().split()))
                     for link in card.elements(tag="a")]
            candidate = next(((href, title) for href, title in links if "/careers/JobDetail/" in href), None)
            if not candidate:
                raise ValueError("TotalEnergies card has no job link")
            url, title = candidate
            url = urljoin(address, url)
            path = urlsplit(url)
            match = re.fullmatch(r"/en_US/careers/JobDetail/[^/]+/(\d+)/?", path.path)
            if path.scheme != "https" or path.hostname != TOTAL or not match or match[1] in seen:
                raise ValueError("Unexpected or repeated TotalEnergies posting link")
            seen.add(match[1])
            if "Switzerland" in lines(card).splitlines():
                yield Posting("totalenergies", match[1], title, "TotalEnergies", "", url, url)
        next_link = next(root.elements(tag="a", css="paginationNextLink"), None)
        if next_link is None:
            return
        address = urljoin(address, next_link.attrs.get("href", ""))
        path = urlsplit(address)
        offset += len(cards)
        if (path.scheme != "https" or path.hostname != TOTAL
                or not path.path.startswith("/en_US/careers/SearchJobs")
                or parse_qs(path.query).get("jobOffset") != [str(offset)]):
            raise ValueError("TotalEnergies did not advance to the requested page")


def talendo(client):
    page = 1
    seen = set()
    while True:
        url = TALENDO_URL + "?" + urlencode({"region_ids[]": TALENDO_REGIONS, "page": page}, doseq=True)
        root = Markup(client.get(url)).root
        jobs = next((node for node in root.elements() if node.attrs.get("id") == "jobs_results"), None)
        if not jobs:
            raise ValueError("Talendo results container not found")
        fresh = 0
        for link in jobs.elements(tag="a"):
            detail = link.attrs.get("data-responsive-turbo-mobile-href-value", "")
            if not detail:
                continue
            url = urljoin(TALENDO_URL, detail)
            path = urlsplit(url)
            match = re.fullmatch(r"/en/unternehmen/[^/]+/(\d+)-[^/]+/?", path.path)
            listing_number = parse_qs(urlsplit(link.attrs.get("href", "")).query).get("job_id")
            title = next(link.elements(tag="h3"), None)
            if (path.scheme != "https" or path.hostname != TALENDO or not match
                    or listing_number != [match[1]] or title is None):
                raise ValueError("Talendo list and detail link identifiers do not match")
            if match[1] in seen:
                continue
            fresh += 1
            seen.add(match[1])
            yield Posting("talendo", match[1], " ".join(title.text().split()), "talendo", "", url, url)
        nav = next((node for node in root.elements() if node.attrs.get("id") == "jobs_pagination"), None)
        next_link = next((link for link in nav.elements(tag="a") if link.attrs.get("aria-label") == "Next"), None) if nav else None
        if not fresh and (page > 1 or next_link):
            raise ValueError("Talendo returned a repeated or empty results page")
        if not seen and "no jobs" not in lines(jobs).casefold():
            raise ValueError("Talendo openings could not be verified")
        if next_link is None:
            return
        page += 1
        path = urlsplit(urljoin(TALENDO_URL, next_link.attrs.get("href", "")))
        params = parse_qs(path.query)
        if (path.scheme != "https" or path.hostname != TALENDO or path.path != "/en/jobs"
                or params.get("page") != [str(page)] or set(params.get("region_ids[]", [])) != set(TALENDO_REGIONS)):
            raise ValueError("Talendo did not preserve pagination and region filters")


def radancy_jobs(client, source, employer, listing, *, page_in_path=False):
    origin = urlsplit(listing)
    seen = set()
    page = 1
    total = None
    while True:
        address = listing
        if page > 1 and page_in_path:
            address = origin._replace(path=f"{origin.path.rsplit('/', 1)[0]}/{page}").geturl()
        elif page > 1:
            params = parse_qs(origin.query, keep_blank_values=True)
            params["p"] = [str(page)]
            address = origin._replace(query=urlencode(params, doseq=True)).geturl()
        root = Markup(client.get(address)).root
        results = next((x for x in root.elements() if x.attrs.get("id") == "search-results"), None)
        if results is None:
            raise ValueError(f"{employer} results metadata not found")
        meta = results.attrs
        if int(meta["data-current-page"]) != page or meta["data-facet-term"] != "2658434":
            raise ValueError(f"{employer} did not preserve the page number and Swiss filter")
        count = int(meta["data-total-job-results"])
        if total is not None and count != total:
            raise ValueError(f"{employer} result count changed during pagination")
        total = count
        if not total:
            return
        body = next((x for x in results.elements() if x.attrs.get("id") == "search-results-list"), None)
        if body is None:
            raise ValueError(f"{employer} result list not found")
        on_page = {}
        for link in body.elements(tag="a"):
            url = urljoin(address, link.attrs.get("href", ""))
            path = urlsplit(url)
            match = re.fullmatch(r"/(?:en/)?job/[^/]+/[^/]+/\d+/(\d+)/?", path.path)
            if not match:
                continue
            title = next((x for x in link.elements() if x.tag in {"h2", "h3"}), None)
            name = lines(title) if title is not None else next(iter(lines(link).splitlines()), "")
            if path.scheme != "https" or path.hostname != origin.hostname or not name:
                raise ValueError(f"Unexpected {employer} listing link")
            location = next(link.elements(css="job-location"), None)
            on_page[match[1]] = Posting(source, match[1], " ".join(name.split()),
                                         employer, lines(location) if location else "", url, url)
        size = int(meta["data-records-per-page"])
        pages = int(meta["data-total-pages"])
        if size < 1 or pages < page or len(on_page) != min(size, total - len(seen)) or seen.intersection(on_page):
            raise ValueError(f"{employer} postings do not match the published result count")
        seen.update(on_page)
        yield from on_page.values()
        if page == pages:
            if len(seen) != total:
                raise ValueError(f"{employer} last page did not reach the published result count")
            return
        page += 1


def cargill(client):
    yield from radancy_jobs(client, "cargill", "Cargill", CARGILL_URL)


def loreal(client):
    yield from radancy_jobs(client, "loreal", "L’Oréal", LOREAL_URL)


def bd(client):
    yield from radancy_jobs(client, "bd", "BD", BD_URL)


def takeda(client):
    yield from radancy_jobs(client, "takeda", "Takeda", TAKEDA_URL, page_in_path=True)


def sanofi(client):
    yield from radancy_jobs(client, "sanofi", "Sanofi", SANOFI_URL)


def jti(client):
    yield from sap_category(client, JTI_URL, "jti", "JTI")


def bunge(client):
    yield from sap_category(client, BUNGE_URL, "bunge", "Bunge")


def nestle(client):
    yield from sap_category(client, NESTLE_URL, "nestle", "Nestlé")


def ey(client):
    yield from sap_category(client, EY_URL, "ey", "EY")


def swissre(client):
    yield from sap_category(client, SWISS_RE_URL, "swissre", "Swiss Re")


def rolex(client):
    yield from sap_category(client, ROLEX_URL, "rolex", "Rolex")


def _workday_swiss_location_ids(facets):
    ids = []
    for facet in facets or ():
        groups = facet.get("values") or ()
        if facet.get("facetParameter") == "locationMainGroup":
            for group in groups:
                if group.get("facetParameter") == "locations":
                    for item in group.get("values") or ():
                        label = (item.get("descriptor") or "").casefold()
                        if any(city in label for city in WORKDAY_SWISS_CITIES):
                            ids.append(item["id"])
        elif facet.get("facetParameter") == "locations":
            for item in groups:
                label = (item.get("descriptor") or "").casefold()
                if any(city in label for city in WORKDAY_SWISS_CITIES):
                    ids.append(item["id"])
    return list(dict.fromkeys(ids))


def workday_jobs(client, source, employer, host, site, *, facet_mode="country"):
    tenant = host.split(".", 1)[0]
    origin = f"https://{host}"
    api = f"{origin}/wday/cxs/{tenant}/{site}"
    if facet_mode == "locations":
        probe = json.loads(client.get(f"{api}/jobs", json_body={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""}))
        if probe.get("userAuthenticated"):
            raise ValueError(f"{employer} did not return a public list")
        swiss_ids = _workday_swiss_location_ids(probe.get("facets"))
        if not swiss_ids:
            return
        applied_facets = {"locations": swiss_ids}
    else:
        applied_facets = {"locationCountry": [WORKDAY_SWITZERLAND]}

    seen = set()
    total = None
    size = 20
    while total is None or len(seen) < total:
        offset = len(seen)
        payload = {"appliedFacets": applied_facets, "limit": size, "offset": offset, "searchText": ""}
        response = json.loads(client.get(f"{api}/jobs", json_body=payload))
        if response["userAuthenticated"]:
            raise ValueError(f"{employer} did not return a stable public list")
        count = int(response["total"])
        jobs = response["jobPostings"]
        if total is None:
            total = count
            if facet_mode == "country":
                location_facets = (group for facet in response["facets"] if facet.get("facetParameter") == "locationMainGroup"
                                   for group in facet["values"] if group.get("facetParameter") == "locationCountry")
                swiss = next((item for group in location_facets for item in group["values"]
                              if item.get("id") == WORKDAY_SWITZERLAND), None)
                if total and (swiss is None or int(swiss["count"]) != total):
                    raise ValueError(f"{employer} country facet does not match the result count")
        elif count and count != total:
            raise ValueError(f"{employer} did not return a stable public list")
        if len(jobs) != min(size, total - offset):
            raise ValueError(f"{employer} page size does not match the result count")
        for job in jobs:
            detail = job["externalPath"]
            ref = re.fullmatch(r"/job/(?:[^/?#]+/)?[^/?#]+_([A-Za-z0-9-]+)/?", detail)
            if not ref or ref[1] in seen:
                raise ValueError(f"Unexpected {employer} posting ID or link")
            base_ref = re.sub(r"-\d+$", "", ref[1])
            bullets = job.get("bulletFields") or []
            if ref[1] not in bullets and base_ref not in bullets:
                raise ValueError(f"Unexpected {employer} posting ID or link")
            seen.add(ref[1])
            loc_text = job.get("locationsText") or ""
            location = f"{loc_text}, CH" if loc_text and "location" not in loc_text.casefold() and "ch" not in loc_text.casefold() and "switzerland" not in loc_text.casefold() else (loc_text or "Switzerland")
            yield Posting(source, ref[1], job["title"], employer, location,
                          f"{origin}/en-US/{site}{detail}", f"{api}{detail}")


def trafigura(client):
    yield from workday_jobs(client, "trafigura", "Trafigura", TRAFIGURA, "TrafiguraCareerSite")


def lombardodier(client):
    yield from workday_jobs(client, "lombardodier", "Lombard Odier", LOMBARD_ODIER, "Lombard_Odier_Careers", facet_mode="locations")


def temenos(client):
    yield from workday_jobs(client, "temenos", "Temenos", TEMENOS, "Temenoscareers", facet_mode="locations")


def lseg(client):
    yield from workday_jobs(client, "lseg", "LSEG", LSEG, "Careers", facet_mode="country")


def richemont(client):
    yield from workday_jobs(client, "richemont", "Richemont", RICHEMONT, "richemont", facet_mode="country")


def caterpillar(client):
    yield from workday_jobs(client, "caterpillar", "Caterpillar", CATERPILLAR, "CaterpillarCareers", facet_mode="country")


def ferring(client):
    yield from workday_jobs(client, "ferring", "Ferring Pharmaceuticals", FERRING, "Ferring", facet_mode="locations")


def gunvor(client):
    yield from workday_jobs(client, "gunvor", "Gunvor", GUNVOR, "Gunvor_Careers", facet_mode="locations")


def swisscom(client):
    yield from workday_jobs(client, "swisscom", "Swisscom", SWISSCOM, "SwisscomExternalCareers", facet_mode="locations")


def _pcsx_swiss_locations(locations):
    result = []
    for loc in locations or ():
        text = str(loc or "").strip()
        if not text:
            continue
        folded = text.casefold()
        if (any(tok in folded for tok in ("switzerland", "suisse", "schweiz", "svizzera"))
                or re.search(r"(?:^|[\s,\-/])ch$", folded)
                or any(city in folded for city in ("geneva", "genève", "geneve", "la plaine", "boudry",
                                                   "kaiseraugst", "lausanne", "zurich", "zürich", "basel",
                                                   "steinhausen", "neuchatel", "neuchâtel"))):
            result.append(text)
    return list(dict.fromkeys(result))


def eightfold_pcsx_jobs(client, source, employer, host, domain):
    offset = 0
    total = None
    seen = set()
    while total is None or offset < total:
        params = {
            "domain": domain,
            "query": "",
            "location": "Switzerland",
            "start": offset,
            "sort_by": "timestamp",
        }
        raw = json.loads(client.get(f"https://{host}/api/pcsx/search?{urlencode(params)}"))
        if raw.get("status") not in (None, 200):
            raise ValueError(f"{employer} PCSX API returned status {raw.get('status')}")
        data = raw.get("data") or {}
        count = int(data.get("count") or 0)
        positions = data.get("positions") or []
        if total is None:
            total = count
        elif abs(count - total) > 10:
            raise ValueError(f"{employer} PCSX result count changed unexpectedly during pagination")
        if not positions:
            if total - offset > 5:
                raise ValueError(f"{employer} PCSX search stopped before the published total")
            break
        offset += len(positions)
        for item in positions:
            key = str(item.get("id") or "")
            title = (item.get("name") or "").strip()
            if not key.isdigit() or not title:
                raise ValueError(f"Unexpected {employer} PCSX posting identifier or title")
            if key in seen:
                continue
            seen.add(key)
            swiss = _pcsx_swiss_locations(item.get("locations") or item.get("standardizedLocations"))
            if not swiss:
                continue
            pos_path = item.get("positionUrl") or f"/careers/job/{key}"
            public_url = urljoin(f"https://{host}", pos_path)
            detail_url = f"https://{host}/api/pcsx/position_details?{urlencode({'position_id': key, 'domain': domain, 'hl': 'en'})}"
            yield Posting(source, key, title, employer, " / ".join(swiss), public_url, detail_url,
                          kind=str(item.get("department") or ""), revision=str(item.get("postedTs") or ""))


def dsmfirmenich(client):
    yield from eightfold_pcsx_jobs(client, "dsmfirmenich", "dsm-firmenich", DSM_FIRMENICH, DSM_FIRMENICH_DOMAIN)


def bms(client):
    yield from eightfold_pcsx_jobs(client, "bms", "Bristol Myers Squibb", BMS, BMS_DOMAIN)


def bnpparibas(client):
    seen = set()
    for start_url in BNPPARIBAS_URLS:
        visited = set()
        next_url = start_url
        while next_url and next_url not in visited:
            visited.add(next_url)
            root = Markup(client.get(next_url)).root
            for card in root.elements(css="block-job"):
                link = next(card.elements(tag="a", css="crd__link"), None) or next(card.elements(tag="a"), None)
                if link is None:
                    continue
                href = urljoin(next_url, link.attrs.get("href", ""))
                parsed = urlsplit(href)
                if parsed.scheme != "https" or parsed.hostname != BNPPARIBAS or "/jobs/" not in parsed.path:
                    raise ValueError("Unexpected BNP Paribas Suisse posting link")
                slug = parsed.path.strip("/").rsplit("/", 1)[-1]
                title = lines(link)
                if not slug or not title:
                    raise ValueError("Unexpected BNP Paribas Suisse posting identifier or title")
                if slug in seen:
                    continue
                seen.add(slug)
                loc_node = next(card.elements(css="crd__location"), None)
                raw_loc = lines(loc_node) if loc_node else ""
                clean_loc = re.sub(r"^CH[-\s]+", "", raw_loc).strip()
                location = f"{clean_loc}, CH" if clean_loc else "Switzerland"
                kind_node = next(card.elements(css="crd__type"), None)
                kind = lines(kind_node) if kind_node else ""
                canonical = parsed._replace(query="", fragment="").geturl()
                yield Posting("bnpparibas", slug, title, "BNP Paribas Suisse", location, canonical, canonical, kind=kind)
            nxt = next(
                (a for a in root.elements(tag="a")
                 if "nextpostslink" in a.attrs.get("class", "").split() or a.attrs.get("rel") == "next"),
                None,
            )
            next_url = urljoin(next_url, nxt.attrs["href"]) if nxt and nxt.attrs.get("href") else ""


def jobroom(client):
    """Official Swiss Federal SECO / RAV portal (Romandie data/analytics/ML/Logitech queries)."""
    base = {
        "workloadPercentageMin": 10,
        "workloadPercentageMax": 100,
        "permanent": None,
        "companyName": None,
        "onlineSince": 14,
        "displayRestricted": False,
        "professionCodes": [],
        "keywords": [],
        "communalCodes": [],
    }
    queries = (
        {**base, "cantonCodes": ["GE"], "keywords": ["data"]},
        {**base, "cantonCodes": ["VD"], "keywords": ["data"]},
        {**base, "cantonCodes": ["NE"], "keywords": ["data"]},
        {**base, "cantonCodes": ["GE", "VD", "NE"], "keywords": ["analytics"]},
        {**base, "cantonCodes": ["GE", "VD", "NE"], "keywords": ["machine learning"]},
        {**base, "cantonCodes": ["GE", "VD", "NE"], "keywords": ["data science"]},
        {**base, "cantonCodes": ["GE", "VD", "NE"], "keywords": ["business analyst"]},
        {**base, "cantonCodes": ["GE", "VD", "NE"], "keywords": ["quantitative"]},
        {**base, "cantonCodes": ["GE", "VD", "NE"], "keywords": ["statistique"]},
        {**base, "cantonCodes": ["GE", "VD", "NE"], "keywords": ["python"]},
        {**base, "onlineSince": 60, "cantonCodes": ["GE", "VD", "NE"], "companyName": "Logitech"},
    )
    seen = set()
    for payload in queries:
        for page in range(5):
            endpoint = f"https://{JOBROOM}/jobadservice/api/jobAdvertisements/_search?page={page}&size=20&sort=date_desc"
            try:
                raw_resp = client.get(
                    endpoint,
                    json_body=payload,
                    request_headers={
                        "Origin": f"https://{JOBROOM}",
                        "Referer": f"https://{JOBROOM}/job-search",
                        "Accept-Language": "en-US,en;q=0.9",
                    },
                )
            except HTTPError as err:
                snippet = ""
                try:
                    snippet = " ".join(err.read().decode("utf-8", "replace").split())[:120]
                except OSError:
                    pass
                raise ValueError(f"Job-Room HTTP {err.code}: {snippet or err.reason}") from err
            items = json.loads(raw_resp)
            if not isinstance(items, list):
                raise ValueError("Job-Room search did not return a posting list")
            for entry in items:
                ad = entry.get("jobAdvertisement") or {}
                jid = str(ad.get("id") or "")
                if not jid or jid in seen:
                    continue
                jc = ad.get("jobContent") or {}
                descs = jc.get("jobDescriptions") or []
                raw_title = (descs[0].get("title") if descs else "") or ""
                title = " ".join(plain(unescape(raw_title)).split())
                if not title:
                    continue
                seen.add(jid)
                company = ((jc.get("company") or {}).get("name") or "Employer (Job-Room)").strip()
                loc_obj = jc.get("location") or {}
                city = (loc_obj.get("city") or "").strip()
                canton = (loc_obj.get("cantonCode") or "").strip()
                location = f"{city}, {canton}, CH" if city and canton else (f"{city}, CH" if city else (f"{canton}, CH" if canton else "Switzerland"))
                emp = jc.get("employment") or {}
                wmin, wmax = emp.get("workloadPercentageMin"), emp.get("workloadPercentageMax")
                work_type = f"{wmin}-{wmax}%" if wmin and wmax and wmin != wmax else (f"{wmax or wmin}%" if (wmin or wmax) else "")
                ext = (jc.get("externalUrl") or "").strip()
                public_url = ext if ext.startswith("https://") else f"https://{JOBROOM}/job-search/{jid}"
                detail_url = f"https://{JOBROOM}/jobadservice/api/jobAdvertisements/{jid}"
                kind = "Temporary" if emp.get("permanent") is False else ("Permanent" if emp.get("permanent") is True else "")
                yield Posting("jobroom", jid, title, company, location, public_url, detail_url,
                              kind=kind, work_type=work_type, revision=str(ad.get("updatedTime") or ""))
            if len(items) < 20:
                break


def epflip(client):
    """Official EPFL Innovation Park public startup & corporate job board."""
    raw = json.loads(client.get(f"https://{EPFLIP}/api/jobs/query"))
    rows = raw.get("data") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        raise ValueError("EPFL Innovation Park jobs feed did not return a list")
    seen = set()
    for item in rows:
        if item.get("archived") or item.get("hidden"):
            continue
        jid = str(item.get("id") or "")
        title = (item.get("title") or "").strip()
        url = (item.get("URL") or "").strip()
        if not jid or not title or jid in seen:
            continue
        seen.add(jid)
        employer = (item.get("companyName") or "EPFL Innovation Park").strip()
        company_type = (item.get("companyType") or "").strip()
        is_student = bool(item.get("isStudentJob"))
        # Flag explicit non-Swiss locations embedded in title (e.g. "(Alzenau DE)")
        loc_match = re.search(r"\(([A-Za-zÀ-ÿ -]+)\s+(DE|FR|US|UK|IT|AT)\)\s*$", title)
        location = f"{loc_match.group(1).strip()}, {loc_match.group(2)}" if loc_match else "Ecublens / Lausanne, CH"
        kind = "Student Job" if is_student else company_type
        parts = [title, f"Company: {employer}" + (f" ({company_type})" if company_type else ""), f"Location: {location}"]
        if is_student:
            parts.append("Category: Student Job (EPFL Innovation Park)")
        if url.startswith("https://"):
            parts.append(f"Application link: {url}")
        public_url = url if url.startswith("https://") else f"https://{EPFLIP}/jobs"
        yield Posting("epflip", jid, title, employer, location, public_url, "",
                      kind=kind, body="\n".join(parts), revision=str(item.get("created") or ""))


def jseek(client):
    """Official jseek.co public AI-agent API (focused Romandie intern/entry data & AI queries)."""
    romandie = "canton-of-geneva-switzerland,canton-of-vaud-switzerland,canton-of-neuchatel-switzerland"
    queries = (
        {"loc": "canton-of-geneva-switzerland", "sen": "intern", "q": "data"},
        {"loc": "canton-of-vaud-switzerland", "sen": "intern", "q": "data"},
        {"loc": "canton-of-neuchatel-switzerland", "sen": "intern", "q": "data"},
        {"loc": romandie, "sen": "intern", "q": "analytics"},
        {"loc": romandie, "sen": "intern", "q": "machine learning"},
        {"loc": romandie, "sen": "intern", "q": "ai"},
        {"loc": romandie, "sen": "intern", "q": "python"},
        {"loc": romandie, "sen": "entry", "q": "data"},
        {"loc": romandie, "sen": "entry", "q": "machine learning"},
    )
    seen = set()
    for params in queries:
        data = json.loads(client.get(f"https://{JSEEK}/api/v1/search?{urlencode(params)}"))
        for comp in data.get("companies") or ():
            employer = (comp.get("name") or "Employer (jseek)").strip()
            comp_slug = (comp.get("slug") or "").strip()
            for post in comp.get("topPostings") or ():
                pid = str(post.get("id") or "")
                title = (post.get("title") or "").strip()
                if not pid or not title or pid in seen:
                    continue
                seen.add(pid)
                loc = (post.get("location") or "Switzerland").strip()
                if "ch" not in loc.casefold() and "switzerland" not in loc.casefold():
                    loc = f"{loc}, CH"
                public_url = f"https://{JSEEK}/en/company/{comp_slug}?show={pid}" if comp_slug else f"https://{JSEEK}/"
                sen = params.get("sen", "")
                query_tag = params.get("q", "")
                body = "\n".join(filter(None, (
                    title,
                    f"Company: {employer}",
                    f"Location: {loc}",
                    f"Seniority: {'Internship' if sen == 'intern' else 'Entry Level'}" if sen else "",
                    f"Matched query: {query_tag}" if query_tag else "",
                    f"Listing: {public_url}",
                )))
                yield Posting("jseek", pid, title, employer, loc, public_url, "",
                              kind="Internship" if sen == "intern" else "Entry Level", body=body)


def myscience(client):
    """Official myScience.ch Swiss academic & R&D RSS job feed."""
    raw = client.get(MYSCIENCE_FEED)
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", raw)
    cleaned = re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)", "&amp;", cleaned)
    try:
        feed = ElementTree.fromstring(cleaned)
    except ElementTree.ParseError as error:
        snippet = " ".join(raw.split())[:100]
        raise ValueError(f"myScience.ch feed is not valid RSS ({snippet})") from error
    seen = set()
    for item in feed.findall("./channel/item"):
        link = (item.findtext("link") or "").strip()
        parsed = urlsplit(link)
        match = re.match(r"/jobs/id(\d+)\b", parsed.path)
        if parsed.scheme != "https" or parsed.hostname != MYSCIENCE or not match:
            raise ValueError("Unexpected myScience.ch posting link")
        ref = match.group(1)
        if ref in seen:
            continue
        seen.add(ref)
        raw_title = " ".join((item.findtext("title") or "").split())
        title = re.sub(r"^\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}\s*-\s*", "", raw_title).strip()
        if not title:
            continue
        desc = " ".join((item.findtext("description") or "").split())
        if " - " in desc:
            employer, kind = (part.strip() for part in desc.rsplit(" - ", 1))
        else:
            employer, kind = desc or "myScience.ch", ""
        canonical = parsed._replace(query="", fragment="").geturl()
        yield Posting("myscience", ref, title, employer, "", canonical, canonical,
                      kind=kind, revision=(item.findtext("pubDate") or "").strip())


def swissaijob(client):
    """SwissAIJob Romandie AI/ML/Data job listings (Geneva, Lausanne, and Romandie corridor)."""
    urls = {}
    for slug, city_label in SWISSAIJOB_CITY_PAGES:
        html = client.get(f"https://{SWISSAIJOB}/jobs/{slug}")
        root = Markup(html).root
        for script in root.elements(tag="script"):
            if script.attrs.get("type") != "application/ld+json":
                continue
            try:
                blob = json.loads("".join(x for x in script.children if isinstance(x, str)))
            except json.JSONDecodeError:
                continue
            if not isinstance(blob, dict) or blob.get("@type") != "CollectionPage":
                continue
            for entry in ((blob.get("mainEntity") or {}).get("itemListElement") or ()):
                href = (entry.get("url") or "").strip() if isinstance(entry, dict) else ""
                if href and href not in urls:
                    urls[href] = city_label
    try:
        sitemap = ElementTree.fromstring(client.get(SWISSAIJOB_SITEMAP))
    except ElementTree.ParseError as error:
        raise ValueError("SwissAIJob sitemap is not valid XML") from error
    for loc_node in sitemap.iter():
        if not loc_node.tag.endswith("loc") or not loc_node.text:
            continue
        href = loc_node.text.strip()
        if href in urls:
            continue
        parsed = urlsplit(href)
        if parsed.scheme != "https" or parsed.hostname != SWISSAIJOB:
            continue
        m = re.fullmatch(r"/jobs/([a-z0-9-]+-(\d+))/?", parsed.path)
        if not m:
            continue
        slug_body = m.group(1).casefold()
        if any(f"-{tok}-" in f"-{slug_body}-" for tok in SWISSAIJOB_ROMANDIE_SLUGS):
            urls[href] = "Suisse Romande, CH"
    seen = set()
    for href, city_label in urls.items():
        parsed = urlsplit(href)
        m = re.fullmatch(r"/jobs/([a-z0-9-]+)-(\d+)/?", parsed.path)
        if parsed.scheme != "https" or parsed.hostname != SWISSAIJOB or not m:
            continue
        ref = m.group(2)
        if ref in seen:
            continue
        seen.add(ref)
        words = m.group(1).replace("-", " ").strip()
        title = " ".join(w.upper() if w in {"ai", "ml", "bi", "nlp", "llm", "phd", "it", "r&d"} else w.capitalize()
                         for w in words.split())
        canonical = parsed._replace(query="", fragment="").geturl()
        yield Posting("swissaijob", ref, title, "SwissAIJob", city_label, canonical, canonical)


def bcv(client):
    seen = set()
    fetched = 0
    total = None
    page = 0
    while total is None or fetched < total:
        payload = {
            "locale": "fr_FR",
            "pageNumber": page,
            "sortBy": "",
            "keywords": "",
            "location": "",
            "facetFilters": {},
            "brand": "",
            "skills": [],
            "categoryId": 0,
            "alertId": "",
            "rcmCandidateId": "",
        }
        data = json.loads(client.get(f"https://{BCV}/services/recruiting/v1/jobs", json_body=payload))
        count = int(data["totalJobs"])
        rows = data.get("jobSearchResult") or []
        if total is None:
            total = count
        elif abs(count - total) > 10:
            raise ValueError("BCV result count changed unexpectedly during pagination")
        if not rows and fetched < total:
            raise ValueError("BCV search stopped before the published total")
        fetched += len(rows)
        for entry in rows:
            item = entry.get("response") or {}
            ref = str(item.get("id") or "")
            slug = item.get("unifiedUrlTitle") or item.get("urlTitle") or "offre"
            title = (item.get("unifiedStandardTitle") or "").strip()
            if not ref.isdigit() or not title:
                raise ValueError("Unexpected BCV posting identifier or title")
            if ref in seen:
                continue
            seen.add(ref)
            url = f"https://{BCV}/job/{slug}/{ref}-fr_FR"
            yield Posting("bcv", ref, title, "BCV", "Lausanne, CH", url, url,
                          revision=str(item.get("unifiedStandardStart") or ""))
        page += 1


def ubs(client):
    seen = set()
    for site_id in UBS_SITES:
        home = f"https://{UBS}/TGnewUI/Search/Home/Home?partnerid={UBS_PARTNER}&siteid={site_id}"
        root = Markup(client.get(home)).root
        sr_node = next((node for node in root.elements(tag="input") if node.attrs.get("id") == "searchResults"), None)
        tok_node = next((node for node in root.elements(tag="input") if node.attrs.get("name") == "__RequestVerificationToken"), None)
        if not sr_node or not tok_node or not sr_node.attrs.get("value") or not tok_node.attrs.get("value"):
            raise ValueError("UBS BrassRing search metadata or session token missing")
        sr = json.loads(sr_node.attrs["value"])
        rft = tok_node.attrs["value"]
        encrypted = sr.get("EncryptedSession", "")
        kw_fields = sr.get("KeywordCustomSolrFields") or "FORMTEXT21,AutoReq,JobTitle,FORMTEXT23"
        loc_fields = sr.get("LocationCustomSolrFields") or "FORMTEXT2,FORMTEXT23,Location"
        headers = {
            "RFT": rft,
            "__RequestVerificationToken": rft,
            "X-Requested-With": "XMLHttpRequest",
            "Referer": home,
        }
        site_seen = set()
        fetched = 0
        total = None
        page = 1
        while total is None or fetched < total:
            payload = {
                "partnerId": UBS_PARTNER,
                "siteId": site_id,
                "keyword": "",
                "location": "Switzerland",
                "keywordCustomSolrFields": kw_fields,
                "locationCustomSolrFields": loc_fields,
                "linkId": "",
                "Latitude": 0,
                "Longitude": 0,
                "facetfilterfields": {"Facet": []},
                "powersearchoptions": {"PowerSearchOption": []},
                "SortType": "LastUpdated",
                "pageNumber": page,
                "encryptedSessionValue": encrypted,
            }
            resp = json.loads(client.get(
                f"https://{UBS}/TGnewUI/Search/Ajax/ProcessSortAndShowMoreJobs",
                json_body=payload,
                request_headers=headers,
            ))
            count = int(resp.get("JobsCount") or 0)
            jobs = (resp.get("Jobs") or {}).get("Job") or []
            if total is None:
                total = count
            if not jobs:
                if total - fetched > 5:
                    raise ValueError("UBS BrassRing search stopped before the published total")
                break
            fetched += len(jobs)
            fresh_site = 0
            for job in jobs:
                fields = {q.get("QuestionName", "").lower(): (q.get("Value") or "").strip() for q in job.get("Questions") or ()}
                req_id = fields.get("reqid") or ""
                link = (job.get("Link") or "").strip()
                title = fields.get("jobtitle") or ""
                if not req_id or not link or not title:
                    raise ValueError("Unexpected UBS posting record")
                if req_id in site_seen:
                    continue
                site_seen.add(req_id)
                fresh_site += 1
                if req_id in seen:
                    continue
                seen.add(req_id)
                loc = fields.get("formtext23") or fields.get("location") or "Switzerland"
                yield Posting("ubs", req_id, title, "UBS", loc, link, link,
                              kind=fields.get("formtext21") or "", revision=fields.get("lastupdated") or "")
            if jobs and not fresh_site:
                break
            page += 1


def _parse_dwr_vars(script):
    """Safely parse DWR `var sN={}` / `var sN=[]` and `sA.k=v` / `sA[i]=v` assignments without eval."""
    env = {}
    for name, kind in re.findall(r"\bvar\s+(s\d+)=(\{\}|\[\]);", script):
        env[name] = {} if kind == "{}" else []

    def decode_val(raw):
        raw = raw.strip()
        if raw in env:
            return env[raw]
        if raw == "null":
            return None
        if raw == "true":
            return True
        if raw == "false":
            return False
        if raw.startswith('"') and raw.endswith('"'):
            return json.loads(raw)
        if re.fullmatch(r"-?\d+(?:\.\d+)?", raw):
            return float(raw) if "." in raw else int(raw)
        return raw

    token_pat = re.compile(
        r'\b(s\d+)(?:\.([A-Za-z0-9_]+)|\[(\d+)\])\s*=\s*(s\d+|null|true|false|-?\d+(?:\.\d+)?|"(?:\\.|[^"\\])*")\s*;'
    )
    for var, attr, idx, raw_val in token_pat.findall(script):
        target = env.get(var)
        if target is None:
            continue
        val = decode_val(raw_val)
        if attr:
            if isinstance(target, dict):
                target[attr] = val
        else:
            pos = int(idx)
            if isinstance(target, list):
                while len(target) <= pos:
                    target.append(None)
                target[pos] = val
    return env


def pictet(client):
    start_url = f"https://{PICTET}/career?company={PICTET_COMPANY}&lang=en_GB"
    html = client.get(start_url)
    m_sec = re.search(r'var\s+ajaxSecKey\s*=\s*"([^"]+)"', html)
    if not m_sec:
        raise ValueError("Pictet SuccessFactors ajaxSecKey not found")
    sec = m_sec.group(1)
    jsess = client.cookie(PICTET, "JSESSIONID") if hasattr(client, "cookie") else ""
    dwr_headers = {
        "Content-Type": "text/plain",
        "viewId": "/ui/rcmcareer/pages/careersite/career.jsp.xhtml",
        "X-Ajax-Token": sec,
        "Referer": start_url,
        "Origin": f"https://{PICTET}",
    }

    def dwr_call(method, lines):
        endpoint = f"https://{PICTET}/xi/ajax/remoting/call/plaincall/careerJobSearchControllerProxy.{method}.dwr?_s.crb={sec}"
        return client.get(endpoint, raw_body="\n".join(lines), request_headers=dwr_headers)

    init_resp = dwr_call("getInitialJobSearchData", [
        "callCount=1",
        f"page=/career?company={PICTET_COMPANY}&lang=en_GB",
        f"httpSessionId={jsess}",
        "scriptSessionId=1234567890",
        "c0-scriptName=careerJobSearchControllerProxy",
        "c0-methodName=getInitialJobSearchData",
        "c0-id=0",
        "c0-e1=boolean:false",
        "c0-e2=string:",
        "c0-e3=boolean:false",
        "c0-e4=string:Europe/Zurich",
        "c0-param0=Object_Object:{filterOnly:reference:c0-e1,jobAlertId:reference:c0-e2,returnToList:reference:c0-e3,browserTimeZone:reference:c0-e4}",
        "batchId=0",
    ])
    if "_remoteHandleException" in init_resp:
        raise ValueError("Pictet SuccessFactors DWR initial search failed")

    def extract_page(resp):
        env = _parse_dwr_vars(resp)
        pagination = next((v for v in env.values() if isinstance(v, dict) and "totalCount" in v and "pageSize" in v), None)
        if not pagination:
            raise ValueError("Pictet pagination metadata missing in DWR response")
        total = int(pagination["totalCount"])
        page_size = int(pagination["pageSize"])
        records = [v for v in env.values() if isinstance(v, dict) and "id" in v and "title" in v and "otherValues" in v]
        return total, page_size, records

    total, page_size, records = extract_page(init_resp)
    seen = set()
    page = 1
    while True:
        for rec in records:
            ref = str(rec["id"])
            if not ref.isdigit() or ref in seen:
                continue
            seen.add(ref)
            fields = {}
            for group in rec.get("otherValues") or ():
                if isinstance(group, list):
                    for cell in group:
                        if isinstance(cell, dict) and cell.get("fieldId"):
                            fields[cell["fieldId"]] = cell.get("shortVal") or cell.get("longVal") or ""
            country = str(fields.get("filter1") or "").strip()
            city = str(fields.get("filter2") or "").strip()
            level = str(fields.get("filter3") or "").strip()
            if country and country.casefold() not in {"switzerland", "suisse", "schweiz", "ch"}:
                continue
            location = f"{city}, CH" if city else "Switzerland"
            job_url = (
                f"https://{PICTET}/career?career_ns=job_listing&company={PICTET_COMPANY}"
                f"&navBarLevel=JOB_SEARCH&rcm_site_locale=en_GB&career_job_req_id={ref}"
            )
            yield Posting("pictet", ref, str(rec["title"]).strip(), "Pictet", location, job_url, job_url,
                          kind=level, revision=str(rec.get("postingDate") or ""))
        if page * page_size >= total:
            break
        page += 1
        start_row = (page - 1) * page_size + 1
        end_row = min(page * page_size, total)
        next_resp = dwr_call("search", [
            "callCount=1",
            f"page=/career?company={PICTET_COMPANY}&lang=en_GB",
            f"httpSessionId={jsess}",
            "scriptSessionId=1234567890",
            "c0-scriptName=careerJobSearchControllerProxy",
            "c0-methodName=search",
            "c0-id=0",
            f"c0-e1=number:{page}",
            f"c0-e2=number:{page_size}",
            f"c0-e3=number:{start_row}",
            f"c0-e4=number:{end_row}",
            f"c0-e5=number:{total}",
            "c0-e6=Object_Object:{currentPage:reference:c0-e1,pageSize:reference:c0-e2,startRow:reference:c0-e3,endRow:reference:c0-e4,totalCount:reference:c0-e5}",
            "c0-e7=string:JOB_POSTING_DATE",
            "c0-e8=string:DESC",
            "c0-param0=Object_Object:{pagination:reference:c0-e6,sortByColumn:reference:c0-e7,sortOrder:reference:c0-e8}",
            f"batchId={page}",
        ])
        if "_remoteHandleException" in next_resp:
            raise ValueError(f"Pictet SuccessFactors DWR page {page} failed")
        _, _, records = extract_page(next_resp)
        if not records:
            raise ValueError("Pictet pagination returned an empty page before totalCount")


def oracle_jobs(client, source, employer, host, site, *, location_filter="", lang="en", size=10):
    api = f"https://{host}/hcmRestApi/resources/11.13.18.05"
    seen = set()
    total = None
    while total is None or len(seen) < total:
        offset = len(seen)
        finder_parts = [f"siteNumber={site}"]
        if location_filter:
            finder_parts.append(f"location={location_filter}")
        finder_parts.extend([f"limit={size}", f"offset={offset}"])
        query = urlencode({"onlyData": "true", "expand": "requisitionList",
                           "finder": f"findReqs;{','.join(finder_parts)}"})
        result, = json.loads(client.get(f"{api}/recruitingCEJobRequisitions?{query}"))["items"]
        jobs = result["requisitionList"]
        count = int(result["TotalJobsCount"])
        if (result["SiteNumber"] != site or int(result["Offset"]) != offset
                or (total is not None and abs(count - total) > 5)
                or (not jobs and offset < count) or len(jobs) > size):
            raise ValueError(f"{employer} page does not match the requested range")
        total = count
        if not total:
            return
        for job in jobs:
            ref = str(job["Id"])
            if not ref.isdigit() or ref in seen:
                raise ValueError(f"Unexpected {employer} posting ID")
            seen.add(ref)
            if job.get("PrimaryLocationCountry") != "CH":
                continue
            url = f"https://{host}/hcmUI/CandidateExperience/{lang}/sites/{site}/job/{ref}"
            detail_query = urlencode({"onlyData": "true", "finder": f"ById;Id={ref},siteNumber={site}"})
            yield Posting(source, ref, job["Title"], employer, job.get("PrimaryLocation") or "Switzerland", url,
                          f"{api}/recruitingCEJobRequisitionDetails?{detail_query}",
                          revision=str(job.get("PostedDate") or ""))


def elca(client):
    yield from oracle_jobs(client, "elca", "ELCA", ORACLE, ELCA_SITE)


def jpmorgan(client):
    yield from oracle_jobs(client, "jpmorgan", "J.P. Morgan", JPMORGAN, "CX_1001",
                           location_filter="Switzerland", size=25)


def oracle(client):
    yield from oracle_jobs(client, "oracle", "Oracle", ORACLE_CORP, "CX_1",
                           location_filter="Switzerland", size=25)


def chubb(client):
    yield from oracle_jobs(client, "chubb", "Chubb", CHUBB, "CX_1",
                           location_filter="Switzerland", size=25)


def ubp(client):
    yield from oracle_jobs(client, "ubp", "UBP", UBP, "CX_1", size=25)


def etatvaud(client):
    yield from oracle_jobs(client, "etatvaud", "Canton of Vaud", ETATVAUD, "CX_1", lang="fr", size=25)


def greenhouse_jobs(client, source, employer, slug, *, board_host="job-boards.greenhouse.io"):
    api_url = f"https://{GREENHOUSE}/v1/boards/{slug}/jobs"
    data = json.loads(client.get(api_url))
    if len(data["jobs"]) != int(data["meta"]["total"]):
        raise ValueError(f"{employer} feed size differs from its declared total")
    seen = set()
    for job in data["jobs"]:
        place = (job.get("location") or {}).get("name") or ""
        if not re.search(r"\b(?:Switzerland|Suisse|Schweiz|Geneva|Genève|Lausanne|Zurich|Zürich|Basel|Bern|Zug|Neuchâtel)\b",
                         place, re.I):
            continue
        ref = str(job["id"])
        link = urlsplit(job["absolute_url"])
        if (not ref.isdigit() or ref in seen or link.scheme != "https" or link.hostname != board_host
                or link.path.rstrip("/") != f"/{slug}/jobs/{ref}"):
            raise ValueError(f"Unexpected {employer} posting ID or link")
        seen.add(ref)
        yield Posting(source, ref, job["title"].strip(), employer, place, job["absolute_url"], f"{api_url}/{ref}",
                      revision=job.get("updated_at") or "")


def capco(client):
    yield from greenhouse_jobs(client, "capco", "Capco", "capco")


def proton(client):
    yield from greenhouse_jobs(client, "proton", "Proton", "proton", board_host="job-boards.eu.greenhouse.io")


def workable_jobs(client, source, employer, slug):
    seen = set()
    token = None
    while True:
        payload = {"query": "", "location": [], "department": [], "worktype": [], "remote": []}
        if token:
            payload["token"] = token
        data = json.loads(client.get(f"https://{WORKABLE}/api/v3/accounts/{slug}/jobs", json_body=payload))
        rows = data.get("results") or []
        for job in rows:
            code = str(job.get("shortcode") or "").strip()
            title = (job.get("title") or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]+", code) or not title:
                raise ValueError(f"Unexpected {employer} Workable posting identifier or title")
            if code in seen:
                continue
            seen.add(code)
            places = list(job.get("locations") or ())
            if job.get("location"):
                places.insert(0, job["location"])
            swiss_locs = []
            for place in places:
                if not isinstance(place, dict):
                    continue
                cc = (place.get("countryCode") or "").upper()
                country = (place.get("country") or "").casefold()
                if cc == "CH" or country in {"switzerland", "suisse", "schweiz"}:
                    city = (place.get("city") or "").strip()
                    swiss_locs.append(f"{city}, CH" if city else "Switzerland")
            if not swiss_locs:
                continue
            public_url = f"https://{WORKABLE}/{slug}/j/{code}/"
            detail_url = f"https://{WORKABLE}/api/v2/accounts/{slug}/jobs/{code}"
            yield Posting(source, code, title, employer, " / ".join(dict.fromkeys(swiss_locs)),
                          public_url, detail_url, work_type=str(job.get("type") or ""),
                          revision=str(job.get("published") or ""))
        token = data.get("nextPage")
        if not token or not rows:
            break


def unit8(client):
    yield from workable_jobs(client, "unit8", "Unit8", "unit8")


def visium(client):
    yield from workable_jobs(client, "visium", "Visium", "visium")


def expedia(client):
    base = f"https://{EXPEDIA}"
    filters = {"filter[country]": "Switzerland"}
    listing = client.get(f"{base}/jobs/?{urlencode(filters)}")
    root = Markup(listing).root
    heading = next(root.elements(tag="h2", css="Results__title"), None)
    if heading is None or not (match := re.fullmatch(r"([\d,]+) positions? in Switzerland", lines(heading))):
        raise ValueError("Expedia did not publish the Swiss result count")
    total = int(match[1].replace(",", ""))
    page_count = re.search(r'\bnumpages\s*=\s*"(\d+)"', listing)
    token = re.search(r'"calcToken"\s*:\s*"([A-Za-z0-9.]+)"', listing)
    size = 25
    pages = (total + size - 1) // size
    if page_count is None or int(page_count[1]) != pages or (pages > 1 and token is None):
        raise ValueError("Expedia did not publish consistent pagination")
    seen = set()
    for page in range(pages):
        if page:
            query = urlencode({**filters, "mypage": page, "ctok": token[1]})
            root = Markup(client.get(f"{base}/calc-results/?{query}")).root
        rows = list(root.elements(tag="li", css="Results__list__item"))
        if len(rows) != min(size, total - len(seen)):
            raise ValueError("Expedia page does not match the Swiss result count")
        for row in rows:
            link = next(row.elements(tag="a", css="view-job-button"), None)
            title = next(row.elements(css="Results__list__title"), None)
            city = next(row.elements(css="Results__list__location"), None)
            path = urlsplit(urljoin(base, link.attrs.get("href", ""))) if link else None
            ref = re.fullmatch(r"/job/[^/]+/[^/]+/(R-\d+(?:-\d+)?)/?", path.path) if path else None
            location = lines(city) if city else ""
            if (not ref or path.scheme != "https" or path.hostname != EXPEDIA or ref[1] in seen or title is None
                    or "switzerland" not in location.casefold()):
                raise ValueError("Expedia result is missing a unique posting ID or Swiss location")
            seen.add(ref[1])
            url = path._replace(query="", fragment="").geturl()
            yield Posting("expedia", ref[1], lines(title), "Expedia Group", location, url, url)


def jibe_jobs(client, source, employer, host, *, path_prefix=""):
    page = 1
    total = None
    seen = set()
    size = 20
    while total is None or len(seen) < total:
        query = urlencode({"country": "Switzerland", "limit": size, "page": page, "lang": "en-us"})
        result = json.loads(client.get(f"https://{host}/api/jobs?{query}"))
        jobs = result["jobs"]
        count = int(result["totalCount"])
        if (total is not None and count != total) or len(jobs) != min(size, count - len(seen)):
            raise ValueError(f"{employer} page does not match the published result count")
        total = count
        for row in jobs:
            job = row["data"]
            ref = str(job["slug"])
            if (not re.fullmatch(r"[A-Za-z0-9-]+", ref) or ref in seen or job["country_code"] != "CH"
                    or not job["searchable"] or job.get("internal")):
                raise ValueError(f"Unexpected {employer} posting ID, country, or visibility")
            seen.add(ref)
            url = f"https://{host}{path_prefix}/jobs/{ref}?lang=en-us"
            body = plain(job.get("description"))
            if body and (qualifications := plain(job.get("qualifications"))):
                body += f"\nQualifications\n{qualifications}"
            yield Posting(source, ref, job["title"], employer, job.get("full_location") or "Switzerland", url, url,
                          work_type=job.get("employment_type") or "", body=body)
        page += 1


def sita(client):
    yield from jibe_jobs(client, "sita", "SITA", SITA)


def pepsico(client):
    yield from jibe_jobs(client, "pepsico", "PepsiCo", PEPSICO, path_prefix="/main")


def ea(client):
    seen = set()
    for term in ("Switzerland", "Geneva"):
        address = f"https://{EA}/en_US/careers/SearchJobs?{urlencode({'search': term})}"
        offset = 0
        while True:
            root = Markup(client.get(address)).root
            cards = list(root.elements(css="article--result"))
            if not cards:
                break
            for card in cards:
                links = [(link.attrs.get("href", ""), " ".join(link.text().split()))
                         for link in card.elements(tag="a")]
                candidate = next(((href, title) for href, title in links if "/careers/JobDetail/" in href and title), None)
                if not candidate:
                    continue
                url, title = candidate
                url = urljoin(address, url)
                path = urlsplit(url)
                match = re.fullmatch(r"/en_US/careers/JobDetail/[^/]+/(\d+)/?", path.path)
                if path.scheme != "https" or path.hostname != EA or not match:
                    raise ValueError("Unexpected Electronic Arts posting link")
                if match[1] in seen:
                    continue
                card_lines = lines(card).splitlines()
                meta_line = next((row for row in card_lines[1:] if "•" in row or "," in row), "")
                loc_part = meta_line.split("•", 1)[0].strip()
                folded = loc_part.casefold()
                if not any(tok in folded for tok in ("switzerland", "suisse", "schweiz", "geneva", "genève", "geneve",
                                                     "lausanne", "zurich", "zürich")):
                    continue
                seen.add(match[1])
                yield Posting("ea", match[1], title, "Electronic Arts", loc_part or "Switzerland", url, url)
            next_link = next(root.elements(tag="a", css="paginationNextLink"), None)
            if next_link is None:
                break
            offset += len(cards)
            address = urljoin(address, next_link.attrs.get("href", ""))
            path = urlsplit(address)
            if path.scheme != "https" or path.hostname != EA:
                raise ValueError("Unexpected Electronic Arts pagination link")


def deloitte(client):
    address = DELOITTE_URL
    seen = set()
    visited = set()
    while address and address not in visited:
        visited.add(address)
        root = Markup(client.get(address)).root
        cards = list(root.elements(css="article--result"))
        if not cards:
            if not seen and "no job" in lines(root).casefold():
                return
            raise ValueError("Deloitte Switzerland search did not expose job cards")
        for card in cards:
            links = [(link.attrs.get("href", ""), " ".join(link.text().split()))
                     for link in card.elements(tag="a")]
            candidate = next(((href, title) for href, title in links if "/CHCareers/JobDetail/" in href and title), None)
            if not candidate:
                continue
            url, title = candidate
            url = urljoin(address, url)
            path = urlsplit(url)
            match = re.fullmatch(r"/CHCareers/JobDetail/[^/]+/(\d+)/?", path.path)
            if path.scheme != "https" or path.hostname != DELOITTE or not match:
                raise ValueError("Unexpected Deloitte Switzerland posting link")
            if match[1] in seen:
                continue
            seen.add(match[1])
            card_lines = lines(card).splitlines()
            loc_raw = card_lines[1].strip() if len(card_lines) > 1 else ""
            location = f"{loc_raw}, CH" if loc_raw and "ch" not in loc_raw.casefold() and "switzerland" not in loc_raw.casefold() else (loc_raw or "Switzerland")
            kind = card_lines[2].strip() if len(card_lines) > 2 and not card_lines[2].startswith("Posted:") else ""
            yield Posting("deloitte", match[1], title, "Deloitte", location, url, url, kind=kind)
        next_link = next(root.elements(tag="a", css="paginationNextLink"), None)
        if next_link is None:
            break
        address = urljoin(address, next_link.attrs.get("href", ""))
        path = urlsplit(address)
        if path.scheme != "https" or path.hostname != DELOITTE:
            raise ValueError("Unexpected Deloitte Switzerland pagination link")


def msci(client):
    public = f"https://{MSCI}"
    html = client.get(f"{public}/job-search")
    app = re.search(r'window\.AG_ID\s*=\s*"([A-Z0-9]+)"', html)
    key = re.search(r'window\.AG_KEY\s*=\s*"([A-Za-z0-9_-]+)"', html)
    index = re.search(r'window\.AG_INDEX\s*=\s*\{\s*"default"\s*:\s*"([A-Za-z0-9_-]+)"', html)
    if not app or app[1] != MSCI_APP or not key or not index:
        raise ValueError("MSCI's public search configuration changed")
    endpoint = f"https://{MSCI_SEARCH}/1/indexes/{index[1]}"
    headers = {"X-Algolia-Application-Id": app[1], "X-Algolia-API-Key": key[1]}
    facet_query = urlencode({"facets": '["town_city_country"]', "maxValuesPerFacet": 1000, "hitsPerPage": 1})
    summary = json.loads(client.get(f"{endpoint}?{facet_query}", request_headers=headers))
    if not summary.get("exhaustiveFacetsCount"):
        raise ValueError("MSCI location facet is incomplete")
    if not int(summary["nbHits"]):
        return
    regions = summary["facets"]["town_city_country"]
    swiss = [label for label in regions if label.rsplit("|", 1)[-1].strip().casefold()
             in {"switzerland", "suisse", "schweiz", "svizzera"}]
    if not swiss:
        return
    seen = set()
    total = None
    page = 0
    size = 100
    while total is None or len(seen) < total:
        query = urlencode({"facetFilters": json.dumps([[f"town_city_country:{label}" for label in swiss]]),
                           "hitsPerPage": size, "page": page})
        result = json.loads(client.get(f"{endpoint}?{query}", request_headers=headers))
        count = int(result["nbHits"])
        jobs = result["hits"]
        if (int(result["page"]) != page or not result.get("exhaustiveNbHits")
                or (total is not None and count != total) or len(jobs) != min(size, count - len(seen))):
            raise ValueError("MSCI page does not match the reported Swiss results")
        total = count
        for job in jobs:
            ref = str(job["ats_requisition_id"])
            path = urlsplit(urljoin(public, job["jd_url"]))
            if (not re.fullmatch(r"[A-Za-z0-9-]+", ref) or ref in seen or path.scheme != "https" or path.hostname != MSCI
                    or not path.path.startswith("/job/") or path.path.rstrip("/").rsplit("/", 1)[-1] != ref
                    or job["town_city_country"] not in swiss):
                raise ValueError("Unexpected MSCI posting ID, link, or location")
            seen.add(ref)
            url = path._replace(query="", fragment="").geturl()
            yield Posting("msci", ref, job["title"], "MSCI", job["town_city_country"], url, url,
                          kind=job.get("position_type") or "", work_type=job.get("contract_type") or "")
        page += 1


def icrc(client):
    root = Markup(client.get(ICRC_URL)).root
    heading = next((node for node in root.elements()
                    if node.attrs.get("id") == "tile-search-results-label"), None)
    bounds = re.fullmatch(r"Showing \d+ to \d+ of (\d+) Jobs?", lines(heading)) if heading else None
    if bounds is None:
        raise ValueError("ICRC headquarters result count not available")
    visible = {tile.attrs.get("data-url") for tile in root.elements(css="job-tile")}
    try:
        feed = ElementTree.fromstring(client.get(ICRC_FEED))
    except ElementTree.ParseError as error:
        raise ValueError("ICRC headquarters feed is not valid RSS") from error
    postings = {}
    for item in feed.findall("./channel/item"):
        path = urlsplit(item.findtext("link", ""))
        ref = re.fullmatch(r"/job/[^/]+/(\d+)/?", path.path)
        title = item.findtext("title", "")
        label = re.fullmatch(r"(.+) \(((?:[^()]|\([^()]*\))+), ([A-Z]{2})(?:, [^()]*)?\)", title)
        if path.scheme != "https" or path.hostname != ICRC or not ref or not label or ref[1] in postings:
            raise ValueError("ICRC headquarters feed has an unexpected posting")
        url = path._replace(query="", fragment="").geturl()
        postings[ref[1]] = Posting("icrc", ref[1], label[1], "ICRC", f"{label[2]}, {label[3]}", url, url)
    if len(postings) != int(bounds[1]) or not visible <= {urlsplit(p.url).path for p in postings.values()}:
        raise ValueError("ICRC headquarters feed does not match the public list")
    yield from postings.values()


def labcorp(client):
    page = 1
    size = 10
    total = None
    seen = set()
    query = urlencode({"filter[country][0]": "Switzerland"})
    while True:
        address = LABCORP_URL if page == 1 else f"{LABCORP_URL}/page/{page}"
        markup = client.get(f"{address}?{query}")
        state = re.search(r"window\.__PRELOAD_STATE__\s*=\s*", markup)
        if not state:
            raise ValueError("Labcorp job search data not available")
        data, _ = json.JSONDecoder().raw_decode(markup, state.end())
        results = data["jobSearch"]
        params = results["params"]
        if (params["filter"].get("country") != ["Switzerland"]
                or int(params.get("page_number", 1)) != page or int(params.get("page_size", size)) != size):
            raise ValueError("Labcorp did not preserve the country filter and page")
        count = int(results["totalJob"])
        jobs = results["jobs"]
        if (total is not None and count != total) or len(jobs) != min(size, count - len(seen)):
            raise ValueError("Labcorp postings do not match the published result count")
        total = count
        for job in jobs:
            posting_id = str(job["reference"])
            url = urljoin(LABCORP_URL, job["originalURL"])
            path = urlsplit(url)
            ref = re.fullmatch(r"/(?:[^/]+/)*job/(\d+)/?", path.path)
            locations = [f"{place['city']}, CH" if place.get("city") else "CH"
                         for place in job["locations"] if place.get("countryAbbr") == "CH"]
            if (path.scheme != "https" or path.hostname != LABCORP or not ref
                    or ref[1] != posting_id or posting_id in seen or not locations):
                raise ValueError("Labcorp result is missing a unique posting ID or Swiss location")
            seen.add(posting_id)
            yield Posting("labcorp", posting_id, job["title"], "Labcorp",
                          " / ".join(dict.fromkeys(locations)), url, url,
                          work_type=" ".join(job.get("employmentType") or []))
        if len(seen) == total:
            return
        page += 1


def st(client):
    offset = 0
    total = None
    seen = set()
    while total is None or offset < total:
        params = {"domain": ST_DOMAIN, "query": "", "location": "Switzerland", "start": offset, "num": 10}
        data = json.loads(client.get(f"https://{ST}/api/apply/v2/jobs?{urlencode(params)}"))
        if data["domain"] != ST_DOMAIN or data.get("isUserAuthenticated"):
            raise ValueError("STMicroelectronics response does not match the public board")
        count = int(data["count"])
        if total is not None and count != total:
            raise ValueError("STMicroelectronics result count changed during pagination")
        total = count
        positions = data["positions"]
        if (not positions and offset < total) or len(positions) + offset > total:
            raise ValueError("STMicroelectronics page does not match the published result count")
        for item in positions:
            key = str(item["id"])
            if not key.isdigit() or key in seen or item.get("isPrivate"):
                raise ValueError("Unexpected STMicroelectronics posting identifier")
            seen.add(key)
            if not any("switzerland" in x.casefold() for x in item.get("locations") or []):
                continue
            url = item["canonicalPositionUrl"]
            path = urlsplit(url)
            if path.scheme != "https" or path.hostname != ST or path.path.rstrip("/") != f"/careers/job/{key}":
                raise ValueError("STMicroelectronics detail link does not match the posting")
            yield Posting("st", key, item["name"], "STMicroelectronics", "Switzerland", url, url)
        offset += len(positions)


def enrich(client, posting):
    data = client.get(posting.detail_url)
    if posting.source in PCSX_SOURCES:
        raw = json.loads(data)
        job = raw.get("data") or {}
        if str(job.get("id") or "") != posting.posting_id or len(body := plain(job.get("jobDescription") or "")) < 80:
            raise ValueError(f"{posting.employer} PCSX detail does not match the requested posting")
        swiss = _pcsx_swiss_locations(job.get("locations") or job.get("standardizedLocations"))
        location = " / ".join(swiss) if swiss else posting.location
        return replace(posting, body=body, location=location,
                       work_type=str(job.get("workLocationOption") or posting.work_type))
    if posting.source == "jobroom":
        ad = json.loads(data)
        jc = ad.get("jobContent") or {}
        if str(ad.get("id") or "") != posting.posting_id or not jc:
            raise ValueError("Job-Room detail does not match the requested posting")
        descs = jc.get("jobDescriptions") or []
        parts = []
        emp = jc.get("employment") or {}
        wmin, wmax = emp.get("workloadPercentageMin"), emp.get("workloadPercentageMax")
        if wmin or wmax:
            pct = f"{wmin}-{wmax}%" if wmin and wmax and wmin != wmax else f"{wmax or wmin}%"
            parts.append(f"Workload: {pct}")
        if emp.get("startDate"):
            parts.append(f"Start date: {emp['startDate']}")
        if emp.get("endDate"):
            parts.append(f"End date: {emp['endDate']}")
        if emp.get("permanent") is False:
            parts.append("Contract: Temporary / Fixed-term")
        langs = []
        for lang in jc.get("languageSkills") or ():
            code = (lang.get("languageIsoCode") or "").upper()
            spoken = lang.get("spokenLevel") or ""
            written = lang.get("writtenLevel") or ""
            if code:
                langs.append(f"{code} (spoken: {spoken}, written: {written})" if spoken or written else code)
        if langs:
            parts.append("Languages: " + ", ".join(langs))
        for desc in descs:
            if d_title := plain(unescape(desc.get("title") or "")):
                parts.append(d_title)
            if d_body := plain(unescape(desc.get("description") or "")):
                parts.append(d_body)
        body = "\n".join(filter(None, parts)).strip()
        if not body:
            raise ValueError("Job-Room detail is empty")
        return replace(posting, body=body)
    if posting.source == "bnpparibas":
        root = Markup(data).root
        article = next(root.elements(tag="article"), None) or next(root.elements(tag="main"), None)
        containers = list(article.elements(tag="div", css="container")) if article else []
        content = max(containers, key=lambda node: len(lines(node)), default=article)
        if content is None or len(body := lines(content)) < 120:
            raise ValueError("BNP Paribas Suisse detail does not contain a full description")
        return replace(posting, body=body)
    if posting.source == "bcv":
        root = Markup(data).root
        desc = next(root.elements(css="jobDisplay"), None) or next(root.elements(css="jobDisplayShell"), None)
        if desc is None or len(body := lines(desc)) < 120:
            raise ValueError("BCV detail does not contain a full description")
        return replace(posting, body=body)
    if posting.source == "pictet":
        root = Markup(data).root
        desc = next(root.elements(css="joqReqDescription"), None) or next(root.elements(css="externalPosting"), None)
        if desc is None or len(body := lines(desc)) < 100:
            raise ValueError("Pictet detail does not contain a full description")
        return replace(posting, body=body)
    if posting.source == "ubs":
        root = Markup(data).root
        pre_node = next((node for node in root.elements(tag="input") if node.attrs.get("id") == "preLoadJSON"), None)
        if not pre_node or not pre_node.attrs.get("value"):
            raise ValueError("UBS detail preLoadJSON not found")
        jd = json.loads(pre_node.attrs["value"])
        questions = ((jd.get("Jobdetails") or {}).get("JobDetailQuestions")) or []
        parts = []
        loc = posting.location
        for q in questions:
            label = (q.get("QuestionName") or "").strip()
            val = plain(str(q.get("AnswerValue") or ""))
            if not val:
                continue
            if q.get("VerityZone", "").lower() in {"formtext23", "location"}:
                loc = val
            parts.append(f"{label}\n{val}" if label else val)
        body = "\n".join(parts).strip()
        if len(body) < 120:
            raise ValueError("UBS detail does not contain a full description")
        return replace(posting, body=body, location=loc)
    if posting.source in WORKDAY_SOURCES:
        job = json.loads(data)["jobPostingInfo"]
        req_id = str(job["jobReqId"])
        base_pid = re.sub(r"-\d+$", "", posting.posting_id)
        if req_id not in {posting.posting_id, base_pid} or not (body := plain(job["jobDescription"])):
            raise ValueError(f"{posting.employer} detail does not match the requested posting")
        locations = [job.get("location"), *(job.get("additionalLocations") or [])]
        location = " / ".join(dict.fromkeys(filter(None, locations)))
        return replace(posting, body=body, location=location or posting.location, work_type=job.get("timeType") or "")
    if posting.source in ORACLE_SOURCES:
        job, = json.loads(data)["items"]
        if str(job["Id"]) != posting.posting_id or not (body := plain(job["ExternalDescriptionStr"])):
            raise ValueError(f"{posting.employer} detail does not match the requested posting")
        for label, key in (("Responsibilities", "ExternalResponsibilitiesStr"), ("Qualifications", "ExternalQualificationsStr")):
            if section := plain(job.get(key)):
                body += f"\n{label}\n{section}"
        return replace(posting, body=body, kind=job.get("ContractType") or "", work_type=job.get("JobSchedule") or "")
    if posting.source in GREENHOUSE_SOURCES:
        job = json.loads(data)
        if str(job["id"]) != posting.posting_id or not (body := plain(unescape(job["content"]))):
            raise ValueError(f"{posting.employer} detail does not match the requested posting")
        return replace(posting, body=body)
    if posting.source in WORKABLE_SOURCES:
        job = json.loads(data)
        if str(job.get("shortcode") or "") != posting.posting_id:
            raise ValueError(f"{posting.employer} detail does not match the requested posting")
        parts = [plain(job.get(k) or "") for k in ("description", "requirements", "benefits")]
        body = "\n\n".join(filter(None, parts)).strip()
        if len(body) < 80:
            raise ValueError(f"{posting.employer} detail does not contain a full description")
        return replace(posting, body=body, work_type=str(job.get("type") or posting.work_type))
    if posting.source == "chuv":
        root = Markup(data).root
        description = next(root.elements(css="job_description"), None)
        if description is None:
            raise ValueError("CHUV detail does not contain a full description")
        ref = next(description.elements(css="refno"), None)
        value = next(ref.elements(css="class_value"), None) if ref else None
        if value is None or lines(value) != posting.posting_id or not next(description.elements(tag="h2"), None):
            raise ValueError("CHUV detail does not match the requested posting")
        return replace(posting, body=lines(description))
    if posting.source in {"epfl", "sicpa", "jti", "bunge", "nestle", "icrc", "ey", "swissre", "rolex"}:
        root = Markup(data).root
        description = next(root.elements(css="jobdescription"), None)
        if description is None or not (body := lines(description)):
            raise ValueError(f"{posting.employer} detail does not contain a description")
        addresses = {node.attrs.get("itemprop"): node.attrs.get("content", "")
                     for node in root.elements(tag="meta") if node.attrs.get("itemprop")}
        city = addresses.get("addressLocality") or addresses.get("streetAddress")
        location = posting.location if posting.source == "icrc" else ", ".join(
            x for x in (city, addresses.get("addressCountry")) if x)
        return replace(posting, body=body, location=location or posting.location)
    if posting.source in {"csem", "vaudoise", "sib", "givaudan", "pg", "talendo", "st", "labcorp", "expedia", "sita", "pepsico", "msci", "swissaijob"} | RADANCY_SOURCES | PHENOM_WIDGET_SOURCES:
        item = next(schema_postings(Markup(data).root), None)
        if not item or not (body := plain(item.get("description", ""))):
            raise ValueError(f"{posting.employer} detail does not contain a full description")
        work_type = item.get("employmentType", "")
        if isinstance(work_type, list):
            work_type = " ".join(work_type)
        if posting.source in {"labcorp", "msci"} and str((item.get("identifier") or {}).get("value")) != posting.posting_id:
            raise ValueError(f"{posting.employer} detail does not match the requested posting")
        if posting.source == "expedia" and item.get("identifier") not in {posting.posting_id, "-".join(posting.posting_id.split("-")[:2])}:
            raise ValueError("Expedia detail does not match the requested posting")
        location = job_location(item, include_all=posting.source in {"talendo", "st", "labcorp"} | RADANCY_SOURCES,
                                swiss_only=posting.source in {"st", "labcorp"}) or posting.location
        if posting.source in ({"givaudan", "pg", "msci"} | PHENOM_WIDGET_SOURCES) and posting.location:
            # The list identifies the Swiss site for postings with multiple locations.
            location = posting.location
        organization = item.get("hiringOrganization")
        org_name = (organization.get("name") or "").strip() if isinstance(organization, dict) else ""
        employer = org_name or posting.employer
        return replace(posting, title=item["title"].strip(), body=body,
                       location=location, employer=employer,
                       work_type=" ".join(filter(None, (posting.work_type, work_type))))
    if posting.source in {"ea", "deloitte"}:
        root = Markup(data).root
        parts = [text for section in root.elements(css="article--details") if (text := lines(section))]
        body = "\n\n".join(parts).strip()
        if len(body) < 120:
            raise ValueError(f"{posting.employer} detail does not contain a full description")
        return replace(posting, body=body)
    if posting.source == "myscience":
        root = Markup(data).root
        container = (next((n for n in root.elements() if n.attrs.get("id") == "middle_content"), None)
                     or next((n for n in root.elements() if n.attrs.get("id") == "maincontent"), None))
        if container is None or len(body := lines(container)) < 120:
            raise ValueError("myScience.ch detail does not contain a full description")
        rows = body.splitlines()
        location = posting.location
        work_type = posting.work_type
        for idx, row in enumerate(rows[:-1]):
            label = row.strip().casefold()
            val = rows[idx + 1].strip()
            if label in {"workplace", "lieu de travail", "arbeitsort"} and val:
                location = val
            elif label in {"occupation rate", "taux d'occupation", "beschäftigungsgrad"} and val:
                work_type = val
        return replace(posting, body=body, location=location, work_type=work_type)
    if posting.source == "totalenergies":
        root = Markup(data).root
        fields = {}
        for section in root.elements(tag="dl"):
            label, value = next(section.elements(tag="dt"), None), next(section.elements(tag="dd"), None)
            if label and value:
                fields[lines(label)] = lines(value)
        labels = {"Context & Environment": "Additional information", "Activities": "Job description",
                  "Candidate Profile": "Qualifications", "Additional Information": "Additional information"}
        description = {}
        for section in root.elements(css="article--details"):
            heading = next(section.elements(tag="h3"), None)
            content = next(section.elements(tag="dd"), None)
            role = labels.get(lines(heading)) if heading else None
            if role and content:
                description.setdefault(role, []).append(lines(content))
        if fields.get("Country") != "Switzerland" or not description.get("Job description"):
            raise ValueError("TotalEnergies detail is missing a Swiss location or full job description")
        body = "\n".join(f"{label}\n" + "\n".join(parts) for label, parts in description.items())
        city = fields.get("City")
        return replace(posting, body=body, location=f"{city}, CH" if city else "",
                       employer=fields.get("Employer company", posting.employer),
                       kind=fields.get("Type of contract", posting.kind))
    if posting.source == "bcge":
        item = next_props(Markup(data).root)["offer"]
        if str(item["id"]) != posting.posting_id or not (body := plain(item["content"])):
            raise ValueError("BCGE detail does not match the requested posting")
        return replace(posting, body=body)
    if posting.source == "biopole":
        root = Markup(data).root
        description = next((section for section in root.elements(css="col-lg-6")
                            if next(section.elements(css="title-container"), None)), None)
        if description is None or len(body := lines(description)) < 150:
            raise ValueError("Biopôle job detail does not contain a full description")
        company = next(root.elements(css="companies"), None)
        employer = next(company.elements(css="company"), None) if company else None
        return replace(posting, body=body, employer=lines(employer) if employer else posting.employer)
    if posting.source == "unine":
        doc = Markup(data).root
        heading = next(doc.elements(tag="h1"), None)
        main = next(doc.elements(tag="body"), None)
        if heading is None or " ".join(heading.text().split()).casefold() != posting.title.casefold() or not main:
            raise ValueError("UniNE detail does not match the requested position")
        body = lines(main)
        if len(body) < 150:
            raise ValueError("UniNE detail does not contain a full description")
        return replace(posting, body=body)
    if posting.source in SMART_SOURCES:
        card = json.loads(data)
        if str(card.get("id", posting.posting_id)) != posting.posting_id:
            raise ValueError("SmartRecruiters detail does not match the requested posting")
        sections = card["jobAd"]["sections"]
        labels = {"jobDescription": "Job description", "qualifications": "Qualifications",
                  "additionalInformation": "Additional information"}
        data = "\n".join(f"{label}\n{body}" for key, label in labels.items()
                         if (body := plain((sections.get(key) or {}).get("text", ""))))
    else:
        data = plain(data)
        if posting.title.casefold() not in data.casefold() and "Entrée en fonction" not in data:
            raise ValueError("UniGE detail does not look like the requested posting")
    if not data.strip():
        raise ValueError("Empty posting description")
    return replace(posting, body=data.strip())


BOARDS = {"swissquote": ("Swissquote", swissquote), "unige": ("UniGE", unige),
          "epfl": ("EPFL", epfl), "sdsc": ("Swiss Data Science Center", sdsc), "csem": ("CSEM", csem),
          "vaudoise": ("Vaudoise Assurances", vaudoise), "unine": ("Université de Neuchâtel", unine),
          "sib": ("SIB Swiss Institute of Bioinformatics", sib), "givaudan": ("Givaudan", givaudan),
          "bcge": ("BCGE", bcge), "sicpa": ("SICPA", sicpa), "biopole": ("Biopôle", biopole),
          "totalenergies": ("TotalEnergies", totalenergies), "ldc": ("Louis Dreyfus Company", ldc),
          "talendo": ("talendo", talendo), "sgs": ("SGS", sgs), "pg": ("Procter & Gamble", pg),
          "st": ("STMicroelectronics", st), "cargill": ("Cargill", cargill),
          "loreal": ("L’Oréal", loreal), "bd": ("BD Switzerland", bd), "jti": ("JTI", jti),
          "bunge": ("Bunge", bunge), "nestle": ("Nestlé", nestle), "cern": ("CERN", cern),
          "icrc": ("ICRC", icrc), "labcorp": ("Labcorp", labcorp),
          "hug": ("HUG", hug), "mirabaud": ("Mirabaud", mirabaud),
          "swissmedical": ("Swiss Medical Network", swissmedical), "chuv": ("CHUV", chuv),
          "takeda": ("Takeda", takeda), "vitol": ("Vitol", vitol), "talan": ("Talan", talan),
          "nexthink": ("Nexthink", nexthink), "sopra": ("Sopra Steria", sopra), "ey": ("EY", ey),
          "trafigura": ("Trafigura", trafigura), "lombardodier": ("Lombard Odier", lombardodier),
          "temenos": ("Temenos", temenos), "lseg": ("LSEG", lseg), "richemont": ("Richemont", richemont),
          "caterpillar": ("Caterpillar", caterpillar), "dsmfirmenich": ("dsm-firmenich", dsmfirmenich),
          "bms": ("Bristol Myers Squibb", bms), "bnpparibas": ("BNP Paribas Suisse", bnpparibas),
          "jobroom": ("Job-Room (SECO)", jobroom), "epflip": ("EPFL Innovation Park", epflip),
          "jseek": ("jseek.co Romandie", jseek),
          "myscience": ("myScience.ch", myscience), "swissaijob": ("SwissAIJob", swissaijob),
          "pictet": ("Pictet", pictet), "ubs": ("UBS", ubs), "bcv": ("BCV", bcv),
          "elca": ("ELCA", elca), "capco": ("Capco", capco),
          "swissre": ("Swiss Re", swissre), "sanofi": ("Sanofi", sanofi), "expedia": ("Expedia Group", expedia),
          "sita": ("SITA", sita), "msci": ("MSCI", msci),
          "merck": ("Merck", merck), "msc": ("MSC", msc), "msccruises": ("MSC Cruises", msccruises),
          "ferring": ("Ferring Pharmaceuticals", ferring), "gunvor": ("Gunvor", gunvor),
          "pepsico": ("PepsiCo", pepsico), "nielseniq": ("NielsenIQ", nielseniq),
          "jpmorgan": ("J.P. Morgan", jpmorgan), "oracle": ("Oracle", oracle), "chubb": ("Chubb", chubb),
          "ea": ("Electronic Arts", ea),
          "rolex": ("Rolex", rolex), "pmi": ("Philip Morris International", pmi),
          "proton": ("Proton", proton), "unit8": ("Unit8", unit8), "visium": ("Visium", visium),
          "deloitte": ("Deloitte", deloitte), "ubp": ("UBP", ubp), "etatvaud": ("Canton of Vaud", etatvaud),
          "swisscom": ("Swisscom", swisscom)}
