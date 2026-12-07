from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sqlite3
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from criteria import assess, read_profiles, stated_duration, stated_hours
from job_search import main, report, run
from profile_sheet import ProfileSheetError, read_live_profiles
from sources import (CHUV_URL, EY_URL, SMART_URL, TAKEDA_URL, UNIGE_URL, WORKDAY_SWITZERLAND, Posting,
                     chuv, elca, enrich, epfl, expedia, ey, givaudan, icrc, labcorp, ldc, msci, radancy_jobs,
                     sita, takeda, trafigura)
from vacancy_archive import export_archive, job_specification_pdf, sections_for


_DEFAULT_PROFILES_PATH = Path(__file__).with_name("profiles.json")
if not _DEFAULT_PROFILES_PATH.is_file():
    _DEFAULT_PROFILES_PATH = Path(__file__).parent / "examples" / "profiles.example.json"
_DEFAULT_CV_PATH = Path(__file__).with_name("cv_profile.json")
if not _DEFAULT_CV_PATH.is_file():
    _DEFAULT_CV_PATH = Path(__file__).parent / "examples" / "candidate.example.json"
PROFILES = read_profiles(_DEFAULT_PROFILES_PATH)


class FakeBoards:
    def __init__(self):
        self.unige_available = True

    def get(self, url):
        if url == SMART_URL + "?limit=100&offset=0":
            return '{"totalFound":0,"content":[]}'
        if url == UNIGE_URL:
            if not self.unige_available:
                raise TimeoutError("simulated feed timeout")
            return json.dumps({"total": 3, "jobs": [
                {"status": "open", "refno": str(i), "title": "Data Analyst",
                 "weblink": f"https://jobs.unige.ch/www/wd_portal.show_job?p_web_site_id=1&p_web_page_id={i}"}
                for i in (11, 12, 13)
            ]})
        if url.startswith("https://jobs.unige.ch/www/wd_portal.show_job?"):
            return "<h2>Data Analyst</h2><p>Travaux de statistique.</p><p>14 heures par semaine.</p><p>Entrée en fonction : 1 mars 2027.</p>"
        raise AssertionError(url)


class SearchTests(unittest.TestCase):
    def test_archive_preserves_each_text_version_and_its_decisions(self):
        client = FakeBoards()
        original = client.get
        generation = 1

        def get(url):
            page = original(url)
            if url == UNIGE_URL:
                data = json.loads(page)
                data["jobs"] = [dict(data["jobs"][0], timestamp=str(generation))]
                data["total"] = 1
                return json.dumps(data)
            return page if generation == 1 else page.replace("14 heures", "20 heures")

        with TemporaryDirectory() as folder, patch.object(client, "get", side_effect=get):
            db = Path(folder) / "jobs.sqlite"
            run(db, PROFILES, client, sources=["unige"])
            run(db, replace(PROFILES, max_hours=12), client, sources=["unige"])
            generation = 2
            run(db, PROFILES, client, sources=["unige"])
            with closing(sqlite3.connect(db)) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM archive_versions").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT count(*) FROM archive_observations").fetchone()[0], 3)
            out = Path(folder) / "review.zip"
            export_archive(db, out, history=True, include_inputs=True)
            with ZipFile(out) as bundle:
                rows = [json.loads(row) for row in bundle.read("vacancies.jsonl").splitlines()]
                self.assertEqual(len(rows), 3)
                self.assertEqual(rows[0]["version"], rows[1]["version"])
                self.assertNotEqual(rows[1]["version"], rows[2]["version"])
                self.assertEqual(rows[0]["decisions"]["Part-time"]["level"], "fit")
                self.assertEqual(rows[1]["decisions"]["Part-time"]["level"], "discuss reduction")
                self.assertIn("20 heures", rows[2]["vacancy"]["body"])
                self.assertTrue(any(f["field"].startswith("Workload check") for f in rows[2]["parsed_fields"]))
                self.assertEqual(len([name for name in bundle.namelist() if name.startswith("inputs/")]), 2)

    def test_archive_keeps_source_sections_and_only_accepts_same_vacancy_attachments(self):
        uri = "https://recrutement.chuv.ch/vacancy/analyst-42.html"
        job = Posting("chuv", "A-42", "Data Analyst", "CHUV", "Lausanne", uri, uri, body="Analyse des données")
        url = "https://recrutement.chuv.ch/wd/plsql/wd_portal.view_blob?p_web_page_id=42&p_type=JOBDOC"
        html = (f'<div class="job_description"><div role="tabpanel" aria-label="Conditions">Temps partiel.</div>'
                f'<a href="{url}">Cahier des charges</a></div>')
        sections = sections_for(job, [(uri, html)])
        self.assertTrue(any(s[0] == "Conditions" and s[3] == "Temps partiel." for s in sections))
        self.assertTrue(any(s[1] == url and s[2] == "link only" for s in sections))
        self.assertTrue(job_specification_pdf(job, url))
        self.assertFalse(job_specification_pdf(job, url.replace("page_id=42", "page_id=43")))
        self.assertFalse(job_specification_pdf(job, url.replace("recrutement.chuv.ch", "example.com")))

    def test_changes_distinguish_new_cards_profile_updates_and_description_updates(self):
        client = FakeBoards()
        original = client.get
        revision = 1

        def get(url):
            page = original(url)
            if url == UNIGE_URL:
                data = json.loads(page)
                data["jobs"] = [dict(data["jobs"][0], timestamp=str(revision))]
                data["total"] = 1
                return json.dumps(data)
            return page if revision == 1 else page.replace("14 heures", "10 heures")

        with TemporaryDirectory() as folder, patch.object(client, "get", side_effect=get):
            db = Path(folder) / "daily.sqlite"

            def scan(profiles):
                changes = []
                stamp, results = run(db, profiles, client, sources=["unige"], changes=changes)
                return changes, report(stamp, results, changes=changes)

            first, _ = scan(PROFILES)
            self.assertEqual([item[0] for item in first], ["New match"])
            self.assertEqual(scan(PROFILES)[0], [])
            lowered = replace(PROFILES, max_hours=12)
            changed, summary = scan(lowered)
            self.assertEqual([item[0] for item in changed], ["Decision updated"])
            self.assertIn("fit → discuss reduction", summary)
            revision = 2
            revised, summary = scan(lowered)
            self.assertEqual([item[0] for item in revised], ["Posting and decision updated"])
            self.assertIn("discuss reduction → fit", summary)

    def test_detail_failure_and_unchanged_recovery_do_not_create_a_change(self):
        client = FakeBoards()
        original = client.get
        broken = False

        def get(url):
            if broken and url != UNIGE_URL:
                raise TimeoutError("detail unavailable")
            return original(url)

        with TemporaryDirectory() as folder, patch.object(client, "get", side_effect=get):
            db = Path(folder) / "daily.sqlite"
            run(db, PROFILES, client, sources=["unige"])
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE posting_details SET checked_at='2000-01-01T00:00:00.000000+00:00'")
            changes = []
            broken = True
            _, failed = run(db, PROFILES, client, sources=["unige"], changes=changes)
            self.assertEqual(failed["UniGE"][0], "partial cards")
            self.assertEqual(changes, [])
            broken = False
            run(db, PROFILES, client, sources=["unige"], changes=changes)
            self.assertEqual(changes, [])

    def test_msci_selects_only_swiss_location_facets(self):
        search_widget = ('<script>window.AG_ID = "RVMOB42DFH"; window.AG_KEY = "test"; '
                         'window.AG_INDEX = {"default":"careers"};</script>')
        index = {"nbHits": 2, "exhaustiveFacetsCount": True,
                 "facets": {"town_city_country": {"Geneva | Switzerland": 1, "Paris | France": 1}}}
        job = {"ats_requisition_id": "2026-42", "title": "Analyst", "town_city_country": "Geneva | Switzerland",
               "jd_url": "/job/finance/geneva/analyst/2026-42"}
        results = {"page": 0, "nbHits": 1, "exhaustiveNbHits": True, "hits": [job]}
        replies = [search_widget, json.dumps(index), json.dumps(results)]
        with patch.object(FakeBoards, "get", side_effect=replies) as fetch:
            posting, = msci(FakeBoards())
        params = parse_qs(urlsplit(fetch.call_args.args[0]).query)
        self.assertEqual(json.loads(params["facetFilters"][0]), [["town_city_country:Geneva | Switzerland"]])
        self.assertEqual(posting.posting_id, "2026-42")

    def test_expedia_next_page_preserves_country_and_public_pagination_value(self):
        def card(number):
            return (f'<li class="Results__list__item"><a class="view-job-button" href="/job/analyst/geneva/R-{number}/">'
                    '<h3 class="Results__list__title">Data Analyst</h3></a>'
                    '<h4 class="Results__list__location">Switzerland - Geneva</h4></li>')

        first = ('<h2 class="Results__title">26 positions in Switzerland</h2>'
                 '<script>numpages = "2"; settings = {"calcToken":"sample.123"}</script>'
                 + "".join(card(i) for i in range(1, 26)))
        with patch.object(FakeBoards, "get", side_effect=[first, card(26)]) as fetch:
            self.assertEqual(len(list(expedia(FakeBoards()))), 26)
        next_page = urlsplit(fetch.call_args.args[0])
        self.assertEqual(next_page.path, "/calc-results/")
        self.assertEqual(parse_qs(next_page.query), {"filter[country]": ["Switzerland"], "mypage": ["1"],
                                                    "ctok": ["sample.123"]})

    def test_sita_reads_descriptions_and_rejects_non_swiss_results(self):
        job = {"slug": "123", "country_code": "CH", "searchable": True, "title": "Data Analyst",
               "full_location": "Geneva, Switzerland", "description": "<p>Analyse de données</p>"}
        listing = {"totalCount": 1, "jobs": [{"data": job}]}
        with patch.object(FakeBoards, "get", return_value=json.dumps(listing)):
            posting, = sita(FakeBoards())
        self.assertEqual(posting.body, "Analyse de données")
        job["country_code"] = "FR"
        with patch.object(FakeBoards, "get", return_value=json.dumps(listing)):
            with self.assertRaisesRegex(ValueError, "country"):
                list(sita(FakeBoards()))

    def test_workday_preserves_swiss_location_for_a_multi_location_job(self):
        posting = {"externalPath": "/job/Paris/Analyst_R123", "bulletFields": ["R123"], "title": "Analyst"}
        swiss = {"descriptor": "Switzerland", "id": WORKDAY_SWITZERLAND, "count": 1}
        group = {"facetParameter": "locationCountry", "values": [swiss]}
        listing = {"total": 1, "userAuthenticated": False, "jobPostings": [posting],
                   "facets": [{"facetParameter": "locationMainGroup", "values": [group]}]}
        detail = {"jobPostingInfo": {"jobReqId": "R123", "jobDescription": "Analyse de données",
                                     "location": "Paris", "additionalLocations": ["Geneva"]}}
        client = FakeBoards()
        with patch.object(client, "get", side_effect=map(json.dumps, (listing, detail))) as fetch:
            job, = trafigura(client)
            self.assertEqual(fetch.call_args.kwargs["json_body"]["appliedFacets"],
                             {"locationCountry": [WORKDAY_SWITZERLAND]})
            self.assertEqual(enrich(client, job).location, "Paris / Geneva")
        listing["facets"] = []
        with patch.object(client, "get", return_value=json.dumps(listing)):
            with self.assertRaisesRegex(ValueError, "country facet"):
                list(trafigura(client))

    def test_elca_counts_foreign_results_when_advancing_the_feed(self):
        def list_page(offset, size):
            jobs = [{"Id": str(ref), "Title": "Analyst", "PrimaryLocationCountry": "IT" if ref < 10 else "CH"}
                    for ref in range(offset, offset + size)]
            return json.dumps({"items": [{"SiteNumber": "CX_1", "Offset": offset, "TotalJobsCount": 11,
                                          "requisitionList": jobs}]})

        with patch.object(FakeBoards, "get", side_effect=[list_page(0, 10), list_page(10, 1)]) as fetch:
            job, = elca(FakeBoards())
        self.assertEqual(job.posting_id, "10")
        self.assertIn("offset=10", parse_qs(urlsplit(fetch.call_args.args[0]).query)["finder"][0])

    def test_ey_keeps_portal_prefix_and_country_filter_during_pagination(self):
        def page(index):
            return (f'<span class="paginationLabel">Results {index} – {index} of 2</span>'
                    f'<a class="jobTitle-link" href="/ey/job/Renens-Data-Analyst/{index}/">Analyst</a>')

        with patch.object(FakeBoards, "get", side_effect=[page(1), page(2)]) as fetch:
            jobs = list(ey(FakeBoards()))
        self.assertEqual([job.posting_id for job in jobs], ["1", "2"])
        self.assertEqual(fetch.call_args_list[0].args[0], EY_URL)
        self.assertEqual(fetch.call_args_list[1].args[0], EY_URL + "&startrow=1")
        self.assertEqual(jobs[1].detail_url, "https://careers.ey.com/ey/job/Renens-Data-Analyst/2/")

    def test_chuv_keeps_public_reference_and_reads_the_published_location(self):
        url = "https://recrutement.chuv.ch/vacancy/data-analyst-42.html"
        feed = json.dumps({"total": 1, "jobs": [{
            "status": "open", "refno": "42-2026", "id": 42, "title": "Analyste de données",
            "weblink": url, "classifications": {
                "location": {"name": "Lieu", "values": [{"class_val": "Lausanne"}]},
                "hours": {"name": "Taux d'activité", "values": [{"class_val": "30 %"}]},
            },
        }]})
        card = ('<div class="job_description"><div class="classification refno">'
                '<div class="class_value">42-2026</div></div><h2>Mission</h2><p>Analyser les données.</p></div>')
        client = FakeBoards()
        with patch.object(client, "get", side_effect={CHUV_URL: feed, url: card}.get):
            job, = chuv(client)
            self.assertEqual((job.posting_id, job.location, job.work_type), ("42-2026", "Lausanne", "30 %"))
            self.assertIn("Analyser les données.", enrich(client, job).body)
        with patch.object(client, "get", return_value=card.replace("42-2026", "43-2026")):
            with self.assertRaisesRegex(ValueError, "does not match"):
                enrich(client, job)

    def test_takeda_uses_the_numbered_path_for_the_next_page(self):
        def results(number):
            return (f'<section id="search-results" data-current-page="{number}" data-facet-term="2658434"'
                    ' data-total-job-results="2" data-total-pages="2" data-records-per-page="1">'
                    f'<div id="search-results-list"><a href="/job/neuchatel/analyst/1113/{number}">Analyst</a>'
                    '</div></section>')

        with patch.object(FakeBoards, "get", side_effect=[results(1), results(2)]) as fetch:
            self.assertEqual([job.posting_id for job in takeda(FakeBoards())], ["1", "2"])
            self.assertEqual(fetch.call_args_list[0].args[0], TAKEDA_URL)
            self.assertEqual(fetch.call_args.args[0], TAKEDA_URL.removesuffix("open") + "2")

    def test_labcorp_advances_with_the_country_filter_and_rejects_unfiltered_pages(self):
        def page(url):
            parsed = urlsplit(url)
            params = parse_qs(parsed.query)
            self.assertEqual(params["filter[country][0]"], ["Switzerland"])
            self.assertIn(parsed.path, {"/jobs", "/jobs/page/2"})
            number = 1 if parsed.path == "/jobs" else 2
            jobs = [{"reference": str(i), "originalURL": f"role/job/{i}", "title": "Data Analyst",
                     "locations": [{"city": "Geneva", "countryAbbr": "CH"}]}
                    for i in (range(1, 11) if number == 1 else (11,))]
            state_params = {"filter": {"country": ["Switzerland"]}}
            if number > 1:
                state_params["page_number"] = number
            return "<script>window.__PRELOAD_STATE__ = " + json.dumps({"jobSearch": {
                "totalJob": 11, "params": state_params, "jobs": jobs
            }}) + ";</script>"

        with patch.object(FakeBoards, "get", side_effect=page) as fetch:
            self.assertEqual([job.posting_id for job in labcorp(FakeBoards())], [str(i) for i in range(1, 12)])
            self.assertEqual(fetch.call_count, 2)
        url = "https://careers.labcorp.com/jobs?filter[country][0]=Switzerland"
        with patch.object(FakeBoards, "get", return_value=page(url).replace('"Switzerland"', '"France"')):
            with self.assertRaisesRegex(ValueError, "country filter"):
                list(labcorp(FakeBoards()))

    def test_icrc_preserves_geneva_location_and_rejects_a_truncated_feed(self):
        listing = ('<span id="tile-search-results-label">Showing 1 to 1 of 1 Job</span>'
                   '<li class="job-tile" data-url="/job/geneva-analyst/42/"></li>')
        rss = ('<rss><channel><item><title>Data Analyst (Geneva (GVA), CH, 123)</title>'
               '<link>https://careers.icrc.org/job/geneva-analyst/42/?feedId=null</link>'
               '</item></channel></rss>')
        with patch.object(FakeBoards, "get", side_effect=[listing, rss]):
            job, = icrc(FakeBoards())
        self.assertEqual((job.posting_id, job.title, job.location), ("42", "Data Analyst", "Geneva (GVA), CH"))
        with patch.object(FakeBoards, "get", side_effect=[listing, "<rss><channel/></rss>"]):
            with self.assertRaisesRegex(ValueError, "does not match the public list"):
                list(icrc(FakeBoards()))

    def test_radancy_checks_declared_count_and_accepts_plain_job_links(self):
        source = (
            '<section id="search-results" data-current-page="1" data-facet-term="2658434"'
            ' data-total-job-results="1" data-total-pages="1" data-records-per-page="15">'
            '<div id="search-results-list"><a href="/en/job/geneva/data-analyst/4/42/">Data Analyst</a>'
            '</div></section>'
        )
        url = "https://jobs.bd.com/en/location/suiza-jobs/159/2658434/2"
        with patch.object(FakeBoards, "get", return_value=source):
            self.assertEqual([j.posting_id for j in radancy_jobs(FakeBoards(), "bd", "BD", url)], ["42"])
        incomplete = source.replace('data-total-job-results="1"', 'data-total-job-results="2"')
        with patch.object(FakeBoards, "get", return_value=incomplete):
            with self.assertRaisesRegex(ValueError, "published result count"):
                list(radancy_jobs(FakeBoards(), "bd", "BD", url))

    def test_smartrecruiters_swiss_scope_uses_lowercase_country_code(self):
        data = json.dumps({"totalFound": 1, "content": [
            {"id": "124", "name": "Data Analyst", "location": {"city": "Geneva", "country": "ch"}}
        ]})
        with patch.object(FakeBoards, "get", return_value=data) as fetch:
            result = list(ldc(FakeBoards()))
        self.assertEqual([job.posting_id for job in result], ["124"])
        self.assertIn("country=ch", fetch.call_args.args[0])
        wrong_country = data.replace('"country": "ch"', '"country": "fr"')
        with patch.object(FakeBoards, "get", return_value=wrong_country):
            with self.assertRaisesRegex(ValueError, "requested country"):
                list(ldc(FakeBoards()))

    def test_givaudan_advances_past_pages_without_swiss_jobs(self):
        international = {"jobSeqNo": "GIVGIVGB1EXTERNALENGLOBAL", "country": "France", "title": "Data Analyst"}
        swiss = {"jobSeqNo": "GIVGIVGB2EXTERNALENGLOBAL", "country": "Switzerland",
                 "location": "Vernier, Switzerland", "title": "Data Analyst"}
        responses = ["<script>phApp.ddo = " + json.dumps({
            "eagerLoadRefineSearch": {"totalHits": 2, "data": {"jobs": [record]}}
        }) + "</script>" for record in (international, swiss)]
        with patch.object(FakeBoards, "get", side_effect=responses) as fetch:
            result = list(givaudan(FakeBoards()))
        self.assertEqual([j.posting_id for j in result], [swiss["jobSeqNo"]])
        self.assertIn("from=1", fetch.call_args.args[0])

    def test_epfl_rejects_a_repeated_first_page(self):
        listing = (
            '<span class="paginationLabel">Results 1 – 1 of 2</span>'
            '<a class="jobTitle-link" href="/job/Lausanne-Data-Analyst/42/">Data Analyst</a>'
        )
        with patch.object(FakeBoards, "get", return_value=listing):
            with self.assertRaisesRegex(ValueError, "did not advance"):
                list(epfl(FakeBoards()))

    def test_selecting_one_source_does_not_call_other_boards(self):
        client = FakeBoards()
        with TemporaryDirectory() as folder, patch.object(client, "get", wraps=client.get) as fetch:
            database = Path(folder) / "jobs.sqlite"
            _, results = run(database, PROFILES, client, sources=["unige"])
            self.assertEqual(set(results), {"UniGE"})
            self.assertTrue(fetch.call_args_list)
            self.assertTrue(all(url.args[0].startswith("https://jobs.unige.ch/") for url in fetch.call_args_list))

    def test_live_profiles_pick_up_sheet_edits(self):
        original = json.loads(_DEFAULT_PROFILES_PATH.read_bytes())
        edited = json.loads(json.dumps(original))
        row = next(row for row in edited["values"] if row[:2] == ["Part-time", "Max hours per week"])
        row[2] = "12"
        with patch("profile_sheet.request_values", side_effect=[original, edited]) as fetch:
            self.assertEqual(read_live_profiles("test-sheet").max_hours, 15)
            self.assertEqual(read_live_profiles("test-sheet").max_hours, 12)
        self.assertEqual(fetch.call_count, 2)
        self.assertTrue(fetch.call_args.args[0].startswith("https://sheets.googleapis.com/"))

    def test_profile_check_does_not_search_or_fall_back(self):
        arguments = ["job_search.py", "--profiles-sheet", "test-sheet", "--check-profiles"]
        with patch("sys.argv", arguments), patch("job_search.run") as search:
            with patch("job_search.read_live_profiles", return_value=PROFILES) as load, redirect_stdout(StringIO()):
                self.assertEqual(main(), 0)
                load.assert_called_once_with("test-sheet")
            with patch("job_search.read_live_profiles", side_effect=ProfileSheetError("Access denied")), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as error:
                    main()
                self.assertEqual(error.exception.code, 2)
            search.assert_not_called()

    def test_distinct_requisitions_repeated_scan_and_source_failure(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "jobs.sqlite"
            client = FakeBoards()
            at, first = run(db, PROFILES, client, sources=("swissquote", "unige"))
            self.assertEqual((len(first["UniGE"][1]), first["UniGE"][2]), (3, 3))
            self.assertIn("statistique", report(at, first))
            _, second = run(db, PROFILES, client, sources=("swissquote", "unige"))
            self.assertEqual(second["UniGE"][2], 0)
            client.unige_available = False
            _, third = run(db, PROFILES, client, sources=("swissquote", "unige"))
            self.assertEqual(third["UniGE"][0], "list error")
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM postings").fetchone()[0], 3)

    def test_cached_details_are_reused_and_scored_with_the_current_profile(self):
        client = FakeBoards()
        with TemporaryDirectory() as folder, patch.object(client, "get", wraps=client.get) as fetch:
            db = Path(folder) / "jobs.sqlite"
            _, initial = run(db, PROFILES, client, sources=["unige"])
            self.assertEqual(fetch.call_count, 4)
            self.assertTrue(all(d["Part-time"].level == "fit" for _, d in initial["UniGE"][1]))
            fetch.reset_mock()
            _, repeat = run(db, replace(PROFILES, max_hours=12), client, sources=["unige"])
            fetch.assert_called_once_with(UNIGE_URL)
            self.assertTrue(all(d["Part-time"].level == "discuss reduction" for _, d in repeat["UniGE"][1]))
            self.assertIn("reused from cache: 3", repeat["UniGE"][3])

    def test_changed_revision_and_expired_details_reload_only_the_affected_cards(self):
        client = FakeBoards()
        original = client.get
        revisions = {}

        def get(url):
            response = original(url)
            if url == UNIGE_URL:
                feed = json.loads(response)
                for card in feed["jobs"]:
                    card["timestamp"] = revisions.get(str(card["refno"]), "")
                return json.dumps(feed)
            return response

        with TemporaryDirectory() as folder, patch.object(client, "get", side_effect=get) as fetch:
            db = Path(folder) / "jobs.sqlite"
            run(db, PROFILES, client, sources=["unige"])
            revisions["11"] = "2026-11-30 12:00:00"
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE posting_details SET checked_at = ? WHERE posting_id = ?",
                             ("2000-01-01T00:00:00.000000+00:00", "12"))
            fetch.reset_mock()
            _, updated = run(db, PROFILES, client, sources=["unige"])
            requested = [call.args[0] for call in fetch.call_args_list]
            self.assertEqual(requested[0], UNIGE_URL)
            self.assertEqual([parse_qs(urlsplit(url).query)["p_web_page_id"][0] for url in requested[1:]], ["11", "12"])
            self.assertIn("reused from cache: 1", updated["UniGE"][3])

    def test_failed_detail_refresh_is_retried_without_using_the_old_text_as_current(self):
        client = FakeBoards()
        original = client.get
        changed = False
        unavailable = False

        def get(url):
            if url == UNIGE_URL and changed:
                return original(url).replace('"Data Analyst"', '"Junior Data Analyst"')
            if unavailable and url != UNIGE_URL:
                raise TimeoutError("simulated detail failure")
            return original(url).replace("Data Analyst", "Junior Data Analyst") if changed else original(url)

        with TemporaryDirectory() as folder, patch.object(client, "get", side_effect=get) as fetch:
            db = Path(folder) / "jobs.sqlite"
            run(db, PROFILES, client, sources=["unige"])
            changed = unavailable = True
            _, failed = run(db, PROFILES, client, sources=["unige"])
            self.assertEqual(failed["UniGE"][0], "partial cards")
            self.assertTrue(all(d["Part-time"].level == "unchecked" for _, d in failed["UniGE"][1]))
            with closing(sqlite3.connect(db)) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM posting_details").fetchone()[0], 3)
            unavailable = False
            fetch.reset_mock()
            _, retried = run(db, PROFILES, client, sources=["unige"])
            self.assertEqual(fetch.call_count, 4)
            self.assertEqual(retried["UniGE"][0], "checked")

    def test_swissquote_gland_and_flexible_short_internship(self):
        job = Posting("swissquote", "1", "MLOps Intern", "Swissquote", "Gland, ch", "", "",
                      body="Start date: 1 June 2027. Flexible starting date. 4-month internship. Option to extend.")
        decision = assess(job, PROFILES)["Internship"]
        self.assertEqual(decision.level, "discuss terms")
        self.assertIn("Start flexibility: flexible", decision.reason)
        self.assertIn("Duration flexibility: flexible", decision.reason)

    def test_duration_requires_context(self):
        self.assertEqual(stated_duration("12 months of experience")[0], None)
        self.assertEqual(stated_duration("Durée : 6 à 10 mois")[0], (6, 10))

    def test_internships_fixed_and_unknown(self):
        job = Posting("swissquote", "1", "Data Analyst Intern", "Swissquote", "Gland, ch", "", "")
        fixed = replace(job, body="Start date: 01.06.2027. Start date is fixed. Duration: 6 months. No extension.")
        unknown = replace(job, body="Duration: 6 months.")
        rejected = assess(fixed, PROFILES)["Internship"]
        self.assertEqual(rejected.level, "restricted")
        self.assertIn("Start — fixed", rejected.reason)
        self.assertIn("Duration — up to 6 months", rejected.reason)
        self.assertNotIn("Scope", rejected.reason)
        self.assertEqual(assess(unknown, PROFILES)["Internship"].level, "discuss terms")
        self.assertIn("Duration flexibility: unknown", assess(unknown, PROFILES)["Internship"].reason)

    def test_hours_and_percentages(self):
        scenarios = (
            ("Assistant\n14 heures par semaine", "within limit"),
            ("Assistant\n16 hours per week", "above limit"),
            ("Assistant 40%\nHours to be agreed", "clarify hours"),
            ("Assistant 35%\nFull-time equivalent is 40 hours per week", "within limit"),
            ("Assistant 40%\nFull-time equivalent is 40 hours per week", "above limit"),
            ("Assistant\nTaux d'activité\n20% à 60%\nBase de 100% : 40 heures par semaine", "clarify hours"),
        )
        for text, expected in scenarios:
            with self.subTest(text=text):
                self.assertEqual(stated_hours(text, 15)[0], expected)
        self.assertEqual(stated_hours("Assistant\n14 hours per week", 12)[0], "above limit")

    def test_empty_detail_is_indeterminate(self):
        job = Posting("unige", "1", "Data Analyst", "UniGE", "Genève", "", "")
        self.assertEqual(assess(job, PROFILES)["Part-time"].level, "unchecked")

    def test_above_hours_limit_can_be_negotiated(self):
        job = Posting("unige", "1", "Data Analyst 50%", "UniGE", "Genève", "", "",
                      body="Full-time equivalent is 40 hours per week.")
        expected = (
            ("", "discuss reduction", "unknown"),
            (" Workload can be reduced.", "discuss reduction", "flexible"),
            (" Workload cannot be reduced.", "restricted", "restricted"),
        )
        for suffix, status, flexibility_status in expected:
            with self.subTest(suffix=suffix):
                decision = assess(replace(job, body=job.body + suffix), PROFILES)["Part-time"]
                self.assertEqual(decision.level, status)
                if status == "restricted":
                    self.assertIn("Reducing to 15 h/wk is excluded", decision.reason)
                    self.assertNotIn("Clarify start", decision.reason)
                else:
                    self.assertIn(f"Reduction flexibility: {flexibility_status}", decision.reason)
                self.assertIn("50% of 40 h/wk = 20 h/wk", decision.reason)
        results = {"UniGE": ("checked", [(job, assess(job, PROFILES))], 1, "")}
        self.assertIn("**discuss reduction**", report("test-date", results))

    def test_matches_in_responsibilities_and_qualifications(self):
        body = ("Description du poste\nAssurer des cours en médecine dentaire.\n"
                "Titre et compétences exigés\nUne expérience en analyse de données est un atout.\n"
                "Taux d'activité\n14 heures par semaine\nEntrée en fonction : 1 mars 2027.")
        job = Posting("unige", "1", "Chargé-e d'enseignement", "UniGE", "Genève", "", "", body=body)
        self.assertEqual(assess(job, PROFILES)["Part-time"].level, "out of scope")
        relevant = replace(job, body=body.replace("Assurer des cours en médecine dentaire.",
                                                 "Faire l’analyse de données et préparer les tableaux de suivi."))
        self.assertEqual(assess(relevant, PROFILES)["Part-time"].level, "fit")

    def test_profile_edit_changes_the_next_run(self):
        with TemporaryDirectory() as folder:
            destination = Path(folder) / "profiles.json"
            payload = json.loads(_DEFAULT_PROFILES_PATH.read_bytes())
            for row in payload["values"]:
                if row[:2] == ["Part-time", "Max hours per week"]:
                    row[2] = "12"
            destination.write_text(json.dumps(payload), encoding="utf-8")
            updated = read_profiles(destination)
        job = Posting("unige", "1", "Data Analyst", "UniGE", "Genève", "", "",
                      body="14 hours per week. Start date: 1 March 2027.")
        self.assertEqual(assess(job, PROFILES)["Part-time"].level, "fit")
        self.assertEqual(assess(job, updated)["Part-time"].level, "discuss reduction")

    def test_work_location_and_shifts_do_not_determine_internship_format(self):
        job = Posting("swissquote", "1", "Data Analyst", "Swissquote", "Neuchâtel, ch", "", "",
                      kind="Entry Level", work_type="Full-time",
                      body="On-site rotating shifts. Start date: 1 July 2027. Duration: 10 months.")
        strict_profile = replace(PROFILES, review_unconfirmed_internship=False)
        rejection = assess(job, strict_profile)["Internship"]
        self.assertEqual(rejection.level, "out of scope")
        self.assertEqual(rejection.reason, "Format — internship option is not stated in the posting.")
        review = assess(job, PROFILES)["Internship"]
        self.assertEqual(review.level, "discuss terms")
        self.assertIn("frame this role as a UniGE internship", review.reason)
        offered = replace(job, body=job.body + " This internship includes data analysis.")
        self.assertEqual(assess(offered, PROFILES)["Internship"].level, "fit")

    def test_unknown_location_and_hours_are_questions_not_blockers(self):
        job = Posting("unige", "1", "Data Analyst", "UniGE", "Fribourg, ch", "", "",
                      body="Taux d'activité: 40 %. Start date: 1 March 2027.")
        decision = assess(job, PROFILES)["Part-time"]
        self.assertEqual(decision.level, "discuss terms")
        self.assertIn("Check commute", decision.reason)
        self.assertIn("Clarify whether up to 15 h/wk is possible", decision.reason)
        self.assertNotIn("Scope", decision.reason)

    def test_outside_swiss_city_is_manual_review_for_both_profiles(self):
        job = Posting("sib", "1", "Data Scientist Intern", "SIB", "Zurich, CH", "", "",
                      body="Start date: 1 July 2027. Duration: 10 months. 12 hours per week. Data analysis.")
        for decision in assess(job, PROFILES).values():
            self.assertTrue(decision.lower_priority)
            self.assertIn("Check commute", decision.reason)
        nearby = replace(job, location="Lausanne, CH")
        self.assertFalse(assess(nearby, PROFILES)["Internship"].lower_priority)

    def test_required_doctorate_blocks_a_relevant_role_in_both_profiles(self):
        job = Posting("sib", "1", "Research Data Analyst", "SIB", "Geneva, CH", "", "",
                      body="Responsibilities\nData analysis.\nRequirements\nPhD in a related field")
        for text in (job.body, "Data analysis. A Ph.D. is required.", "Data analysis.\nProfil\nDiplôme de doctorat en informatique."):
            for decision in assess(replace(job, body=text), PROFILES).values():
                self.assertEqual(decision.level, "out of scope")
                self.assertIn("Education — mandatory PhD", decision.reason)

    def test_optional_doctorate_or_master_alternative_does_not_reject_a_role(self):
        job = Posting("sib", "1", "Data Scientist Intern", "SIB", "Geneva, CH", "", "",
                      body="Start date: 1 July 2027. Duration: 10 months.")
        for text in ("Preferred qualifications\nPhD in a related field",
                     "Requirements\nPhD is not required.", "Requirements\nWork with PhD students.",
                     "Requirements\nPhD-level statistical skills.",
                     "Requirements\nPhD in statistics\nor a Master's degree with relevant experience."):
            with self.subTest(text=text):
                decision = assess(replace(job, body=job.body + "\n" + text), PROFILES)["Internship"]
                self.assertEqual(decision.level, "fit")

    def test_supporting_task_only_stays_out_of_shortlist(self):
        job = Posting("swissquote", "1", "Execution Trader", "Swissquote", "Gland, ch", "", "",
                      body="Execute client orders. Occasionally prepare a dashboard with trade statistics.")
        result = assess(job, PROFILES)["Part-time"]
        self.assertEqual(result.level, "out of scope")
        self.assertIn("dashboard with trade statistics", result.reason)

    def test_senior_is_excluded_and_middle_is_for_review(self):
        junior = Posting("swissquote", "1", "Junior Data Analyst Intern", "Employer", "Geneva, ch", "", "",
                         kind="Mid-Senior Level", body="Start date: 1 July 2027. Duration: 10 months.")
        senior = replace(junior, title="Senior Business Analyst", body="Qualifications\nMinimum five years of experience.")
        for decision in assess(senior, PROFILES).values():
            self.assertEqual(decision.level, "out of scope")
            self.assertIn("Level", decision.reason)
            self.assertIn("required minimum 5 years", decision.reason)
            self.assertNotIn("frame", decision.reason)
        self.assertEqual(assess(junior, PROFILES)["Internship"].level, "fit")
        middle = replace(junior, title="Middle Data Analyst")
        decision = assess(middle, PROFILES)["Internship"]
        self.assertEqual(decision.level, "discuss terms")
        self.assertTrue(decision.lower_priority)

    def test_only_required_experience_is_used_and_ranges_use_the_lower_bound(self):
        job = Posting("unige", "1", "Data Analyst Intern", "UniGE", "Geneva, ch", "", "",
                      body="Start date: 1 July 2027. Duration: 10 months.")
        for requirement in ("Preferred qualifications\n5 years of experience",
                            "Qualifications\n5 years of experience is preferred",
                            "Qualifications\n2–5 years of experience"):
            with self.subTest(requirement=requirement):
                posting = replace(job, body=f"{job.body}\n{requirement}")
                self.assertEqual(assess(posting, PROFILES)["Internship"].level, "fit")
        qualified = replace(job, body=f"{job.body}\nProfil\nAu moins 5 ans d’expérience.")
        self.assertEqual(assess(qualified, PROFILES)["Internship"].level, "out of scope")
        changed = replace(PROFILES, internship_experience_limit=6)
        decision = assess(qualified, changed)["Internship"]
        self.assertEqual(decision.level, "discuss terms")
        self.assertTrue(decision.lower_priority)

    def test_adjacent_data_work_is_visible_for_manual_review(self):
        job = Posting("chuv", "1", "Gestionnaire de données", "CHUV", "Lausanne", "", "",
                      body="Mission\nVous collectez et vérifiez les données.\nTaux d'activité\n30%")
        decision = assess(job, PROFILES)["Part-time"]
        self.assertEqual(decision.level, "discuss terms")
        self.assertIn("adjacent data work", decision.reason)
        self.assertIn("Clarify whether up to 15 h/wk is possible", decision.reason)
        self.assertTrue(decision.lower_priority)

    def test_full_time_with_unknown_flexibility_ranks_below_twenty_hours(self):
        short = Posting("unige", "1", "Data Analyst", "UniGE", "Genève", "", "",
                        body="20 hours per week. Start date: 1 March 2027.")
        full = replace(short, posting_id="2", title="Business Analyst", work_type="Full-time",
                       body="Start date: 1 March 2027.")
        current = assess(full, PROFILES)["Part-time"]
        self.assertEqual(current.level, "discuss reduction")
        self.assertTrue(current.lower_priority)
        self.assertFalse(assess(short, PROFILES)["Part-time"].lower_priority)
        available = replace(full, body=full.body + " Workload can be reduced.")
        self.assertFalse(assess(available, PROFILES)["Part-time"].lower_priority)

    def test_givaudan_deduplicates_repeated_ids_across_pages(self):
        swiss_a = {"jobSeqNo": "GIV1", "country": "Switzerland", "location": "Vernier, Switzerland", "title": "Analyst A"}
        swiss_b = {"jobSeqNo": "GIV2", "country": "Switzerland", "location": "Vernier, Switzerland", "title": "Analyst B"}
        page1 = "<script>phApp.ddo = " + json.dumps({"eagerLoadRefineSearch": {"totalHits": 3, "data": {"jobs": [swiss_a, swiss_b]}}}) + "</script>"
        page2 = "<script>phApp.ddo = " + json.dumps({"eagerLoadRefineSearch": {"totalHits": 3, "data": {"jobs": [swiss_b]}}}) + "</script>"
        with patch.object(FakeBoards, "get", side_effect=[page1, page2]):
            found = list(givaudan(FakeBoards()))
        self.assertEqual([j.posting_id for j in found], ["GIV1", "GIV2"])

    def test_pully_matches_lausanne_region(self):
        job = Posting("elca", "2916", "Data Scientist Intern", "ELCA", "Pully, Switzerland", "", "",
                      body="Start date: 1 July 2027. Duration: 10 months.")
        decision = assess(job, PROFILES)["Internship"]
        self.assertEqual(decision.level, "fit")
        self.assertFalse(decision.lower_priority)

    def test_stage1_judge_filter_keeps_ml_thesis_and_drops_clinical_nurse(self):
        from llm_judge import is_judge_eligible
        thesis = Posting("elca", "2924", "Internship / Master Thesis: Re-invent the CAPTCHA shield",
                         "ELCA", "Pully, Switzerland", "", "", body="Build anti-bot ML models in Python.")
        nurse = Posting("hug", "101", "Infirmier-ère en cardiologie", "HUG", "Genève, CH", "", "",
                        body="Soins aux patients en cardiologie.")
        self.assertTrue(is_judge_eligible(thesis, assess(thesis, PROFILES), PROFILES))
        self.assertFalse(is_judge_eligible(nurse, assess(nurse, PROFILES), PROFILES))

    def test_llm_judge_cache_claude_queue_and_override(self):
        from llm_judge import (
            JUDGE_SCHEMA,
            effective_judgment,
            export_claude_queue,
            import_claude_judgments,
            judge_postings,
            load_cv_profile,
        )
        cv_profile, cv_hash = load_cv_profile(_DEFAULT_CV_PATH)
        job = Posting("elca", "2916", "Internship: Agentic LLM Workflows", "ELCA", "Pully, Switzerland",
                      "https://example.com/2916", "", body="Build Python LLM agents. English working language.")
        decisions = assess(job, PROFILES)

        class FakeJudge:
            batch_size = 6
            pause_seconds = 0

            def __init__(self):
                self.calls = 0

            def evaluate_batch(self, _cv, _profiles, batch):
                self.calls += 1
                return "gemini-3.5-flash-lite", {
                    f"{p.source}:{p.posting_id}": {
                        "posting_key": f"{p.source}:{p.posting_id}",
                        "internship": {"tier": "strong", "score": 92, "language_ok": "yes",
                                       "reason": "Direct LLM and Python fit.", "hr_question": "Is a 10-month duration possible?"},
                        "part_time": {"tier": "reject", "score": 20, "language_ok": "yes",
                                      "reason": "Full-time internship.", "hr_question": ""},
                        "extracted": {"languages_required": "EN", "seniority": "intern", "min_years": 0,
                                      "phd_required": False, "permit_restriction": "", "work_mode": "hybrid"},
                    }
                    for p in batch
                }

        with TemporaryDirectory() as folder:
            db = Path(folder) / "jobs.sqlite"
            queue_path = Path(folder) / "pending_claude_review.json"
            claude_out = Path(folder) / "claude_judgments.json"
            fake = FakeJudge()
            with closing(sqlite3.connect(db)) as conn:
                conn.executescript(JUDGE_SCHEMA)
                cached, stats = judge_postings(conn, [(job, decisions, "v1")], PROFILES, cv_profile, cv_hash, judge=fake)
                self.assertEqual((fake.calls, stats["judged_now"], stats["cached"]), (1, 1, 0))
                # Repeat run uses cache (0 API calls)
                cached2, stats2 = judge_postings(conn, [(job, decisions, "v1")], PROFILES, cv_profile, cv_hash, judge=fake)
                self.assertEqual((fake.calls, stats2["judged_now"], stats2["cached"]), (1, 0, 1))
                queued = export_claude_queue([(job, decisions, "v1")], cached2, PROFILES, cv_hash, queue_path)
                self.assertEqual(queued, 1)
                qdata = json.loads(queue_path.read_text(encoding="utf-8"))
                self.assertEqual(qdata["items"][0]["queue_reason"], "deep_review")
                # Import Claude Tier-2 override
                claude_out.write_text(json.dumps({
                    "profile_hash": qdata["profile_hash"],
                    "cv_hash": qdata["cv_hash"],
                    "model": "claude-sonnet",
                    "evaluations": [{
                        "posting_key": "elca:2916",
                        "version": "v1",
                        "internship": {"tier": "strong", "score": 95, "language_ok": "yes",
                                       "reason": "Strong match with BM25+LLM reranking background.", "hr_question": "July start for 10 months?"},
                        "part_time": {"tier": "reject", "score": 15, "language_ok": "yes",
                                      "reason": "Full-time internship.", "hr_question": ""},
                        "extracted": {"languages_required": "EN", "seniority": "intern", "min_years": 0,
                                      "phd_required": False, "permit_restriction": "", "work_mode": "hybrid"},
                        "deep_notes": "Highlight BM25+LLM reranking project.",
                    }],
                }), encoding="utf-8")
                self.assertEqual(import_claude_judgments(conn, claude_out), 1)
                cached3, _ = judge_postings(conn, [(job, decisions, "v1")], PROFILES, cv_profile, cv_hash, judge=fake)
                provider, _, verdict = effective_judgment(cached3, "v1")
                self.assertEqual((provider, verdict["internship"]["score"]), ("claude", 95))

    def test_telegram_digest_formats_and_chunks(self):
        from notifier import format_digest
        job = Posting("elca", "2916", "Internship <LLM & Agents>", "ELCA", "Pully, CH", "https://example.com/2916", "", body="Python")
        results = {"ELCA": ("checked", [(job, assess(job, PROFILES))], 1, "")}
        judgments = {("v1", "gemini"): ("gemini-3.5-flash-lite", {
            "internship": {"tier": "strong", "score": 90, "language_ok": "yes",
                           "reason": "Strong match.", "hr_question": "Is 10 months possible?"},
            "part_time": {"tier": "reject", "score": 10, "language_ok": "yes", "reason": "Not part-time.", "hr_question": ""},
        })}
        chunks, noteworthy = format_digest(
            "2026-11-30T20:00:00+00:00",
            results,
            judgments=judgments,
            version_by_key={"elca:2916": "v1"},
            changed_keys={"elca:2916"},
        )
        self.assertTrue(noteworthy)
        self.assertEqual(len(chunks), 1)
        self.assertIn("Internship &lt;LLM &amp; Agents&gt;", chunks[0])
        self.assertIn("90/100", chunks[0])

    def test_email_alert_parser_extracts_canonical_links(self):
        from email_ingest import parse_alert_email
        raw = (
            b"From: Pictet Careers <alerts@pictet.com>\r\n"
            b"Subject: New Internship Alert\r\n"
            b"Content-Type: text/html; charset=utf-8\r\n\r\n"
            b'<html><body><a href="https://jobs.pictet.com/job/data-analyst-intern/123?utm_source=email">Data Analyst Intern</a>'
            b'<a href="https://jobs.pictet.com/unsubscribe">Unsubscribe</a></body></html>'
        )
        postings = parse_alert_email(raw)
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0].url, "https://jobs.pictet.com/job/data-analyst-intern/123")
        self.assertEqual(postings[0].title, "Data Analyst Intern")

    def test_slim_cloud_state_skips_raw_payload_blobs(self):
        client = FakeBoards()
        with TemporaryDirectory() as folder:
            db = Path(folder) / "slim.sqlite"
            run(db, PROFILES, client, sources=["unige"], store_payloads=False)
            with closing(sqlite3.connect(db)) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM archive_versions").fetchone()[0], 3)
                self.assertEqual(conn.execute("SELECT count(*) FROM archive_payloads").fetchone()[0], 0)

    def test_workday_locations_facet_and_multipage_zero_total_and_suffixed_id(self):
        from sources import lombardodier
        probe = {"total": 3, "userAuthenticated": False, "jobPostings": [], "facets": [
            {"facetParameter": "locationMainGroup", "values": [
                {"facetParameter": "locations", "values": [
                    {"descriptor": "Geneva", "id": "id-gva", "count": 21},
                    {"descriptor": "Luxembourg", "id": "id-lux", "count": 5},
                ]}
            ]}
        ]}
        page1 = {"total": 21, "userAuthenticated": False, "jobPostings": [
            {"externalPath": f"/job/Geneva/AI-Intern_R{i}", "bulletFields": [f"R{i}"], "title": f"Intern {i}", "locationsText": "Geneva"}
            for i in range(1, 21)
        ]}
        page2 = {"total": 0, "userAuthenticated": False, "jobPostings": [
            {"externalPath": "/job/Geneva/AI-Intern_R21-1", "bulletFields": ["R21"], "title": "Intern 21", "locationsText": "Geneva"}
        ]}
        detail = {"jobPostingInfo": {"jobReqId": "R21", "jobDescription": "<p>Build ML models</p>", "location": "Geneva"}}
        client = FakeBoards()
        with patch.object(client, "get", side_effect=map(json.dumps, (probe, page1, page2, detail))) as fetch:
            jobs = list(lombardodier(client))
            self.assertEqual(len(jobs), 21)
            self.assertEqual(jobs[-1].posting_id, "R21-1")
            enriched = enrich(client, jobs[-1])
            self.assertEqual(enriched.body, "Build ML models")
            self.assertEqual(fetch.call_args_list[1].kwargs["json_body"]["appliedFacets"], {"locations": ["id-gva"]})

    def test_pictet_dwr_pagination_filters_switzerland_and_reads_detail(self):
        from sources import pictet
        landing = '<script>var ajaxSecKey="sec123";</script>'
        page1 = (
            'var s1={};var s2={};var s3=[];var s4={};var s5=[];var s6=[];var s7={};var s8={};var s9={};'
            'var s10={};var s11=[];var s12=[];var s13={};'
            's1.pagination=s2;s2.totalCount=2;s2.pageSize=1;'
            's4.id=1001;s4.title="Data Science Intern";s4.postingDate="28/11/2026";s4.otherValues=s5;'
            's5[0]=s6;s6[0]=s7;s6[1]=s8;s6[2]=s9;'
            's7.fieldId="filter1";s7.shortVal="Switzerland";s8.fieldId="filter2";s8.shortVal="Geneva";'
            's9.fieldId="filter3";s9.shortVal="Interns";'
        )
        page2 = (
            'var s1={};var s2={};var s4={};var s5=[];var s6=[];var s7={};'
            's1.pagination=s2;s2.totalCount=2;s2.pageSize=1;'
            's4.id=1002;s4.title="Luxembourg Role";s4.postingDate="28/11/2026";s4.otherValues=s5;'
            's5[0]=s6;s6[0]=s7;s7.fieldId="filter1";s7.shortVal="Luxembourg";'
        )
        detail = '<div class="joqReqDescription"><p>' + ("Data science internship in Geneva. " * 6) + '</p></div>'
        client = FakeBoards()
        with patch.object(client, "get", side_effect=[landing, page1, page2, detail]):
            jobs = list(pictet(client))
            self.assertEqual(len(jobs), 1)
            self.assertEqual((jobs[0].posting_id, jobs[0].location, jobs[0].kind), ("1001", "Geneva, CH", "Interns"))
            self.assertIn("Data science internship", enrich(client, jobs[0]).body)

    def test_bcv_and_ubs_adapters_parse_listings_and_details(self):
        from sources import bcv, ubs
        bcv_page = json.dumps({"totalJobs": 1, "jobSearchResult": [{"response": {
            "id": 30662, "unifiedStandardTitle": "Data Analyst", "unifiedUrlTitle": "Data-Analyst", "unifiedStandardStart": "01/11/2026"
        }}]})
        bcv_detail = '<div class="jobDisplay"><p>' + ("Analyse de données à Lausanne. " * 8) + '</p></div>'
        client = FakeBoards()
        with patch.object(client, "get", side_effect=[bcv_page, bcv_detail]):
            job, = bcv(client)
            self.assertTrue(job.detail_url.endswith("/30662-fr_FR"))
            self.assertIn("Analyse de données", enrich(client, job).body)

        ubs_home = (
            '<input id="searchResults" value="{&quot;EncryptedSession&quot;:&quot;enc&quot;,&quot;LocationCustomSolrFields&quot;:&quot;Location&quot;}" />'
            '<input name="__RequestVerificationToken" value="tok123" />'
        )
        ubs_ajax = json.dumps({"JobsCount": 1, "Jobs": {"Job": [{
            "Link": "https://jobs.ubs.com/TGnewUI/Search/home/HomeWithPreLoad?partnerid=25008&siteid=5155&PageType=JobDetails&jobid=353375",
            "Questions": [
                {"QuestionName": "reqid", "Value": "353375"},
                {"QuestionName": "jobtitle", "Value": "AI Intern"},
                {"QuestionName": "formtext23", "Value": "Switzerland - Geneva"},
            ],
        }]}})
        ubs_detail = '<input id="preLoadJSON" value="' + json.dumps({"Jobdetails": {"JobDetailQuestions": [
            {"QuestionName": "Your role", "VerityZone": "jobdescription", "AnswerValue": "<p>" + ("Build ML pipelines in Python. " * 8) + "</p>"},
            {"QuestionName": "Location", "VerityZone": "formtext23", "AnswerValue": "Switzerland - Geneva"},
        ]}}).replace('"', "&quot;") + '" />'
        with patch.object(client, "get", side_effect=[ubs_home, ubs_ajax, ubs_home, ubs_ajax, ubs_detail]):
            ujob, = ubs(client)
            self.assertEqual((ujob.posting_id, ujob.location), ("353375", "Switzerland - Geneva"))
            self.assertIn("Build ML pipelines", enrich(client, ujob).body)

    def test_pcsx_and_bnpparibas_adapters_parse_listings_and_details(self):
        from sources import bms, bnpparibas, dsmfirmenich
        page1 = json.dumps({"status": 200, "data": {"count": 2, "positions": [
            {"id": 1001, "name": "Data Science Intern", "locations": ["New Brunswick - NJ - US", "Boudry - CH"],
             "positionUrl": "/careers/job/1001", "department": "R&D", "postedTs": 1764000000},
        ]}})
        page2 = json.dumps({"status": 200, "data": {"count": 2, "positions": [
            {"id": 1002, "name": "US Only Role", "locations": ["New Brunswick - NJ - US"],
             "positionUrl": "/careers/job/1002", "department": "R&D", "postedTs": 1764000000},
        ]}})
        detail = json.dumps({"status": 200, "data": {
            "id": 1001, "locations": ["New Brunswick - NJ - US", "Boudry - CH"], "workLocationOption": "hybrid",
            "jobDescription": "<p>" + ("Applied machine learning and analytics in Boudry. " * 4) + "</p>",
        }})
        client = FakeBoards()
        with patch.object(client, "get", side_effect=[page1, page2, detail]):
            job, = bms(client)
            self.assertEqual((job.posting_id, job.location), ("1001", "Boudry - CH"))
            self.assertEqual(job.url, "https://jobs.bms.com/careers/job/1001")
            enriched = enrich(client, job)
            self.assertIn("Applied machine learning", enriched.body)
            self.assertEqual(enriched.work_type, "hybrid")

        dsm_page = json.dumps({"status": 200, "data": {"count": 1, "positions": [
            {"id": 562949978950392, "name": "Data Science Intern", "locations": ["La Plaine, Switzerland"],
             "positionUrl": "/careers/job/562949978950392", "postedTs": 1764000000},
        ]}})
        with patch.object(client, "get", side_effect=[dsm_page]):
            djob, = dsmfirmenich(client)
            self.assertEqual(djob.location, "La Plaine, Switzerland")
            self.assertEqual(
                assess(replace(djob, body="Start date: 1 July 2027. Duration: 10 months."), PROFILES)["Internship"].level,
                "fit",
            )

        bnp_en = (
            '<ul class="jobs__list"><li class="block-job">'
            '<p class="crd__type">Internship</p>'
            '<h2 class="crd__title"><a class="crd__link" href="https://www.bnpparibas.ch/en/jobs/data-intern-geneva/">Data Intern</a></h2>'
            '<p class="crd__location">CH-Genève</p>'
            '</li></ul>'
        )
        bnp_empty = '<ul class="jobs__list"></ul>'
        bnp_detail = '<main><article><div class="hero">Bread</div><div class="container">' + ("Data analytics internship in Geneva. " * 8) + '</div></article></main>'
        with patch.object(client, "get", side_effect=[bnp_en, bnp_empty, bnp_empty, bnp_detail]):
            bjob, = bnpparibas(client)
            self.assertEqual((bjob.posting_id, bjob.location, bjob.kind), ("data-intern-geneva", "Genève, CH", "Internship"))
            self.assertIn("Data analytics internship", enrich(client, bjob).body)

    def test_jobroom_epflip_and_jseek_adapters(self):
        from sources import epflip, jobroom, jseek
        jr_hit = json.dumps([{"jobAdvertisement": {
            "id": "uuid-1", "updatedTime": "2026-11-30T10:00:00",
            "jobContent": {
                "jobDescriptions": [{"title": "<em>Data</em> Analyst Intern &amp; BI"}],
                "company": {"name": "Logitech Europe S.A."},
                "location": {"city": "Lausanne", "cantonCode": "VD"},
                "employment": {"workloadPercentageMin": 40, "workloadPercentageMax": 60, "permanent": False},
                "externalUrl": "https://example.com/job/1",
            },
        }}])
        jr_det = json.dumps({
            "id": "uuid-1",
            "jobContent": {
                "jobDescriptions": [{"title": "Data Analyst Intern & BI", "description": "Python and SQL analytics in Lausanne."}],
                "employment": {"workloadPercentageMin": 40, "workloadPercentageMax": 60, "permanent": False, "startDate": "2027-07-01"},
                "languageSkills": [{"languageIsoCode": "en", "spokenLevel": "PROFICIENT", "writtenLevel": "PROFICIENT"}],
            },
        })
        client = FakeBoards()
        with patch.object(client, "get", side_effect=[jr_hit] + ["[]"] * 10 + [jr_det]):
            j, = jobroom(client)
            self.assertEqual((j.posting_id, j.title, j.employer, j.work_type),
                             ("uuid-1", "Data Analyst Intern & BI", "Logitech Europe S.A.", "40-60%"))
            det = enrich(client, j)
            self.assertIn("Start date: 2027-07-01", det.body)
            self.assertIn("Python and SQL analytics", det.body)

        ep_json = json.dumps({"data": [
            {"id": 101, "title": "Data/ML engineer", "companyName": "Fusionality", "companyType": "Startup",
             "isStudentJob": False, "archived": False, "hidden": False, "URL": "https://join.com/fusionality/101"},
            {"id": 102, "title": "R&D Engineer (Alzenau DE)", "companyName": "Bühler", "companyType": "Corporate",
             "isStudentJob": False, "archived": False, "hidden": False, "URL": "https://buhler.com/102"},
        ]})
        with patch.object(client, "get", side_effect=[ep_json]):
            items = list(epflip(client))
            self.assertEqual(len(items), 2)
            self.assertEqual((items[0].location, items[1].location), ("Ecublens / Lausanne, CH", "Alzenau, DE"))
            self.assertEqual(items[0].detail_url, "")

        js_hit = json.dumps({"companies": [{"name": "Rolex", "slug": "rolex", "topPostings": [
            {"id": "p-1", "title": "Stagiaire en Data Science appliquée", "location": "Geneva"}
        ]}]})
        with patch.object(client, "get", side_effect=[js_hit] + ['{"companies":[]}'] * 8):
            jj, = jseek(client)
            self.assertEqual((jj.employer, jj.location, jj.detail_url), ("Rolex", "Geneva, CH", ""))
            self.assertIn("Company: Rolex", jj.body)

    def test_gemini_4_hydrogen_default_and_thought_part_filtering(self):
        from llm_judge import DEFAULT_GEMINI_MODELS, GeminiJudge
        self.assertEqual(DEFAULT_GEMINI_MODELS[0], "gemini-4-hydrogen")
        captured = {}

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({
                    "candidates": [{
                        "content": {
                            "parts": [
                                {"thought": True, "text": "Internal reasoning trace..."},
                                {"text": json.dumps({"evaluations": [{"posting_key": "elca:1"}]})},
                            ]
                        }
                    }]
                }).encode("utf-8")

        def fake_urlopen(req, timeout=0):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeResp()

        judge = GeminiJudge("test-key")
        with patch("llm_judge.urlopen", side_effect=fake_urlopen):
            evals = judge._call_model("gemini-4-hydrogen", "Evaluate this posting")
        self.assertEqual(evals, [{"posting_key": "elca:1"}])
        self.assertIn("/models/gemini-4-hydrogen:generateContent", captured["url"])
        self.assertEqual(captured["body"]["generationConfig"]["thinkingConfig"], {"thinkingLevel": "medium"})
        self.assertEqual(captured["timeout"], 90)

    def test_wave1_gem_adapters_phenom_csod_oracle_jibe_ea(self):
        from sources import (BOARDS, GEM_SOURCES, ea, jpmorgan, merck, msc, pepsico)
        self.assertGreaterEqual(len(BOARDS), 81)
        for key in ("merck", "msc", "msccruises", "ferring", "gunvor", "pepsico",
                    "nielseniq", "jpmorgan", "oracle", "chubb", "ea"):
            self.assertIn(key, GEM_SOURCES)
            self.assertIn(key, BOARDS)

        client = FakeBoards()

        # Phenom widgets POST (Merck)
        merck_resp = json.dumps({"refineSearch": {
            "totalHits": 1,
            "data": {"jobs": [{
                "jobSeqNo": "MQAMKDGLOBAL302788", "title": "Internship - ADC modeling (m/f/d)",
                "country": "Switzerland", "location": "Corsier-sur-Vevey, Vaud, Switzerland",
                "jobType": "Internship", "postedDate": "2026-11-30",
            }]},
        }})
        merck_detail = (
            '<html><script type="application/ld+json">'
            + json.dumps({
                "@type": "JobPosting",
                "title": "Internship - ADC modeling (m/f/d)",
                "description": "<p>Applied data science and modeling internship in Corsier-sur-Vevey.</p>",
                "hiringOrganization": {"name": "Merck"},
            })
            + "</script></html>"
        )
        with patch.object(client, "get", side_effect=[merck_resp, merck_detail]):
            mjob, = merck(client)
            self.assertEqual((mjob.posting_id, mjob.location),
                             ("MQAMKDGLOBAL302788", "Corsier-sur-Vevey, Vaud, Switzerland"))
            self.assertIn("Applied data science", enrich(client, mjob).body)

        # Cornerstone OnDemand (MSC Cargo)
        csod_home = '<script>csod.context={"token":"guest-jwt-123"};</script>'
        csod_api = json.dumps({"status": "Success", "data": {
            "totalCount": 1,
            "requisitions": [{
                "requisitionId": 4968,
                "displayJobTitle": "Data Analyst Intern",
                "locations": [{"city": "Geneva", "country": "CH"}],
                "externalDescription": "<p>Analytics and Python internship at MSC Geneva HQ.</p>",
                "postingEffectiveDate": "19/11/2026",
            }],
        }})
        with patch.object(client, "get", side_effect=[csod_home, csod_api]):
            cjob, = msc(client)
            self.assertEqual((cjob.posting_id, cjob.location, cjob.detail_url), ("4968", "Geneva, CH", ""))
            self.assertIn("MSC Geneva HQ", cjob.body)

        # Oracle Cloud HCM with location filter (J.P. Morgan)
        jpm_list = json.dumps({"items": [{
            "SiteNumber": "CX_1001", "Offset": 0, "TotalJobsCount": 1,
            "requisitionList": [{
                "Id": "210813012", "Title": "2027 Private Bank Quant Intern",
                "PrimaryLocation": "Geneve, GE, Switzerland", "PrimaryLocationCountry": "CH",
                "PostedDate": "2026-11-29",
            }],
        }]})
        jpm_det = json.dumps({"items": [{
            "Id": "210813012", "ExternalDescriptionStr": "<p>Quantitative analytics in Geneva.</p>",
            "ContractType": "Internship", "JobSchedule": "Full-time",
        }]})
        with patch.object(client, "get", side_effect=[jpm_list, jpm_det]):
            jjob, = jpmorgan(client)
            self.assertEqual((jjob.posting_id, jjob.location), ("210813012", "Geneve, GE, Switzerland"))
            self.assertIn("Quantitative analytics", enrich(client, jjob).body)

        # Jibe JSON (PepsiCo)
        pep_resp = json.dumps({"totalCount": 1, "jobs": [{"data": {
            "slug": "454394", "title": "Pricing Analytics Intern", "country_code": "CH",
            "full_location": "Geneva, Switzerland", "searchable": True, "internal": False,
            "employment_type": "FULL_TIME", "description": "<p>Pricing and forecasting in Geneva.</p>",
            "qualifications": "<p>Python and SQL.</p>",
        }}]})
        with patch.object(client, "get", side_effect=[pep_resp]):
            pjob, = pepsico(client)
            self.assertEqual(pjob.url, "https://www.pepsicojobs.com/main/jobs/454394?lang=en-us")
            self.assertIn("Pricing and forecasting", pjob.body)

        # EA Avature rejects non-Swiss cards even when search matched keyword
        ea_page = (
            '<div class="article--result">'
            '<a href="https://jobs.ea.com/en_US/careers/JobDetail/Senior-Tax-Analyst/216404">Senior Tax Analyst</a>'
            '<div>Hyderabad, India • Role ID 216404 • Finance</div></div>'
            '<div class="article--result">'
            '<a href="https://jobs.ea.com/en_US/careers/JobDetail/Data-Analyst/216999">Data Analyst</a>'
            '<div>Geneva, Switzerland • Role ID 216999 • Analytics</div></div>'
        )
        ea_det = '<main><div class="article--details">' + ("Data analytics role in Geneva for EA. " * 6) + '</div></main>'
        with patch.object(client, "get", side_effect=[ea_page, "<html></html>", ea_det]):
            ejob, = ea(client)
            self.assertEqual((ejob.posting_id, ejob.location), ("216999", "Geneva, Switzerland"))
            self.assertIn("Data analytics role in Geneva", enrich(client, ejob).body)

    def test_wave2_and_wave3_romandie_adapters(self):
        from sources import deloitte, myscience, proton, swissaijob, unit8
        client = FakeBoards()

        # myScience.ch RSS + detail workplace/occupation extraction
        rss = (
            '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            '<item><title>30 Nov 2026  - Research Assistant in Machine Learning (30%)</title>'
            '<description>Université de Genève - Computer Science</description>'
            '<pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate>'
            '<link>https://www.myscience.ch/jobs/id70999-ra-ml-unige</link></item>'
            '</channel></rss>'
        )
        ms_det = (
            '<div id="middle_content"><h1>Research Assistant in Machine Learning</h1>'
            '<div>Workplace</div><div>Genève - Switzerland</div>'
            '<div>Occupation rate</div><div>30%</div>'
            '<div>' + ("Applied ML and NLP research assistantship at UniGE. " * 5) + '</div></div>'
        )
        with patch.object(client, "get", side_effect=[rss, ms_det]):
            mjob, = myscience(client)
            self.assertEqual((mjob.posting_id, mjob.title, mjob.employer, mjob.kind),
                             ("70999", "Research Assistant in Machine Learning (30%)", "Université de Genève", "Computer Science"))
            enriched = enrich(client, mjob)
            self.assertEqual((enriched.location, enriched.work_type), ("Genève - Switzerland", "30%"))
            self.assertIn("Applied ML and NLP", enriched.body)

        # SwissAIJob city CollectionPage + sitemap Romandie filtering + JSON-LD detail
        geneva_html = (
            '<script type="application/ld+json">'
            + json.dumps({"@type": "CollectionPage", "mainEntity": {
                "itemListElement": [{"url": "https://swissaijob.ch/jobs/acme-geneva-ml-intern-101"}]
            }})
            + '</script>'
        )
        lausanne_html = '<html></html>'
        sitemap_xml = (
            '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            '<url><loc>https://swissaijob.ch/jobs/algorized-etoy-data-scientist-102</loc></url>'
            '<url><loc>https://swissaijob.ch/jobs/bank-zurich-ai-engineer-103</loc></url>'
            '</urlset>'
        )
        ai_det = (
            '<script type="application/ld+json">'
            + json.dumps({
                "@type": "JobPosting", "title": "ML Intern",
                "hiringOrganization": {"name": "Acme AI"},
                "jobLocation": {"address": {"addressLocality": "Geneva", "addressCountry": "CH"}},
                "description": "<p>Build LLM retrieval systems in Geneva.</p>",
            })
            + '</script>'
        )
        with patch.object(client, "get", side_effect=[geneva_html, lausanne_html, sitemap_xml, ai_det]):
            items = list(swissaijob(client))
            self.assertEqual([x.posting_id for x in items], ["101", "102"])
            det = enrich(client, items[0])
            self.assertEqual((det.employer, det.title, det.location), ("Acme AI", "ML Intern", "Geneva, CH"))

        # Proton (Greenhouse EU host)
        pr_list = json.dumps({"meta": {"total": 2}, "jobs": [
            {"id": 5001, "title": "Machine Learning Engineer", "location": {"name": "Geneva; Zurich"},
             "absolute_url": "https://job-boards.eu.greenhouse.io/proton/jobs/5001", "updated_at": "2026-11-30"},
            {"id": 5002, "title": "Designer", "location": {"name": "Paris, France"},
             "absolute_url": "https://job-boards.eu.greenhouse.io/proton/jobs/5002"},
        ]})
        pr_det = json.dumps({"id": 5001, "content": "&lt;p&gt;Applied ML and privacy engineering in Geneva.&lt;/p&gt;"})
        with patch.object(client, "get", side_effect=[pr_list, pr_det]):
            pjob, = proton(client)
            self.assertEqual((pjob.posting_id, pjob.location), ("5001", "Geneva; Zurich"))
            self.assertIn("Applied ML", enrich(client, pjob).body)

        # Unit8 (Workable v3 + v2)
        u8_list = json.dumps({"results": [
            {"shortcode": "ABC123", "title": "Data & AI Intern", "type": "full",
             "location": {"city": "Lausanne", "country": "Switzerland", "countryCode": "CH"}},
            {"shortcode": "XYZ999", "title": "AI Engineer", "type": "full",
             "location": {"city": "Munich", "country": "Germany", "countryCode": "DE"}},
        ]})
        u8_det = json.dumps({
            "shortcode": "ABC123", "type": "full",
            "description": "<p>" + ("Build production ML pipelines for Swiss clients in Lausanne. " * 3) + "</p>",
            "requirements": "<p>Python, SQL, PyTorch.</p>",
        })
        with patch.object(client, "get", side_effect=[u8_list, u8_det]):
            ujob, = unit8(client)
            self.assertEqual((ujob.posting_id, ujob.location), ("ABC123", "Lausanne, CH"))
            self.assertIn("production ML pipelines", enrich(client, ujob).body)

        # Deloitte Switzerland (Avature)
        del_list = (
            '<div class="article--result">'
            '<a href="https://apply.deloitte.ch/CHCareers/JobDetail/Data-Analytics-Intern/25900">Data Analytics Intern</a>'
            '<div>Geneva, Lausanne</div><div>Technology &amp; Transformation</div></div>'
        )
        del_det = '<main><div class="article--details">' + ("Data analytics and BI consulting in Geneva. " * 5) + '</div></main>'
        with patch.object(client, "get", side_effect=[del_list, del_det]):
            djob, = deloitte(client)
            self.assertEqual((djob.posting_id, djob.location), ("25900", "Geneva, Lausanne, CH"))
            self.assertIn("BI consulting in Geneva", enrich(client, djob).body)

    def test_tightened_stage1_filters_and_canonical_cross_board_deduplication(self):
        from criteria import canonical_employer, canonical_title, deduplicate_results
        from llm_judge import is_judge_eligible

        # Postdocs, Managers, Architects, Professors, and pure CFC apprenticeships are excluded.
        for title, body in (
            ("Postdoc position in Gen AI", "Research on generative AI and machine learning in Lausanne."),
            ("Manager - Artificial Intelligence & Data - AI Strategy", "Lead AI strategy and analytics projects in Geneva."),
            ("Enterprise Solution Architect", "Design enterprise data platforms and BI architecture in Geneva."),
            ("Apprentissage de qualiticien·ne en microtechnique CFC", "Formation CFC avec analyse de données à Genève."),
            ("Assesseur·e·s de Justice de paix", "Esprit analytique et sens de la médiation à Lausanne."),
        ):
            job = Posting("epfl", "1", title, "EPFL", "Lausanne, CH", "https://example.com/1", "", body=body)
            decisions = assess(job, PROFILES)
            self.assertEqual(decisions["Internship"].level, "out of scope", title)
            self.assertEqual(decisions["Part-time"].level, "out of scope", title)
            self.assertFalse(is_judge_eligible(job, decisions, PROFILES), title)

        # Explicit internships/stages with Manager or Chef de Projet in title remain eligible!
        intern_mgr = Posting(
            "deloitte", "2", "Product Manager Intern - Data & Analytics", "Deloitte", "Geneva, CH",
            "https://example.com/2", "",
            body="Start date: 1 July 2027. Duration: 10 months. Support data analytics and pricing models.",
        )
        self.assertEqual(assess(intern_mgr, PROFILES)["Internship"].level, "fit")

        # Merck's combined Apprentissage - stagiaire IT stays visible because stagiaire is explicit.
        stagiaire_it = Posting(
            "merck", "3", "Apprentissage - stagiaire Data & BI (m/f/d)", "Merck", "Corsier-sur-Vevey, CH",
            "https://example.com/3", "",
            body="Start date: 1 July 2027. Duration: 10 months. Build BI dashboards and analytics pipelines.",
        )
        self.assertEqual(assess(stagiaire_it, PROFILES)["Internship"].level, "fit")

        # Cross-board deduplication keeps direct board over aggregators, preserves distinct employers & distinct reqs on same board.
        self.assertEqual(canonical_employer("Swiss Federal Institute of Technology Lausanne, EPFL"), "epfl")
        self.assertEqual(canonical_employer("État de Vaud"), canonical_employer("Canton of Vaud"))
        self.assertNotEqual(canonical_employer("MSC"), canonical_employer("MSC Cruises"))
        self.assertEqual(
            canonical_title("AI Agent Builder | Graduate Opportunity 80-100% (f/m/d)"),
            canonical_title("AI Agent Builder | Graduate Opportunity"),
        )

        p_direct = Posting("cern", "10", "Short Term Internship 2027 - Data Science (m/f/d)", "CERN", "Geneva, CH",
                           "https://jobs.smartrecruiters.com/CERN/10", "", body="Full CERN data science description.")
        p_jseek = Posting("jseek", "90", "Short Term Internship 2027 - Data Science", "CERN", "Geneva, CH",
                          "https://jseek.co/en/company/cern?show=90", "", body="Short jseek snippet.")
        p_aijob = Posting("swissaijob", "91", "Short Term Internship 2027 - Data Science 100%", "CERN", "Geneva, CH",
                          "https://swissaijob.ch/jobs/cern-geneva-short-term-91", "", body="Aggregated snippet.")
        p_same_title_other_emp = Posting("rolex", "20", "Data Analyst", "Rolex", "Genève, CH",
                                         "https://www.carrieres-rolex.com/job/20", "", body="Rolex data analyst.")
        p_same_title_vaud = Posting("etatvaud", "21", "Data Analyst", "Canton of Vaud", "Lausanne, CH",
                                    "https://fa-ewrg.fa.ocs.oraclecloud.com/job/21", "", body="Vaud data analyst.")
        p_same_board_req2 = Posting("rolex", "22", "Data Analyst", "Rolex", "Genève, CH",
                                    "https://www.carrieres-rolex.com/job/22", "", body="Second Rolex team req.")

        raw_results = {
            "CERN": ("checked", [(p_direct, assess(p_direct, PROFILES))], 1, ""),
            "jseek.co Romandie": ("checked", [(p_jseek, assess(p_jseek, PROFILES))], 1, ""),
            "SwissAIJob": ("checked", [(p_aijob, assess(p_aijob, PROFILES))], 1, ""),
            "Rolex": ("checked", [
                (p_same_title_other_emp, assess(p_same_title_other_emp, PROFILES)),
                (p_same_board_req2, assess(p_same_board_req2, PROFILES)),
            ], 2, ""),
            "Canton of Vaud": ("checked", [(p_same_title_vaud, assess(p_same_title_vaud, PROFILES))], 1, ""),
        }
        deduped, stats = deduplicate_results(raw_results)
        self.assertEqual(stats["duplicates_collapsed"], 2)
        self.assertEqual(len(deduped["CERN"][1]), 1)
        self.assertEqual(len(deduped["jseek.co Romandie"][1]), 0)
        self.assertEqual(len(deduped["SwissAIJob"][1]), 0)
        self.assertEqual(len(deduped["Rolex"][1]), 2)
        self.assertEqual(len(deduped["Canton of Vaud"][1]), 1)
        self.assertIn("jseek:90", stats["shadowed_keys"])
        self.assertIn("swissaijob:91", stats["shadowed_keys"])

    def test_inline_body_unchanged_not_in_changed_keys_and_myscience_bare_amp(self):
        from sources import myscience

        inline = Posting(
            "epflip", "101", "Data/ML engineer", "Fusionality", "Ecublens / Lausanne, CH",
            "https://join.com/fusionality/101", "", body="Build Python ML pipelines in Lausanne.",
        )
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs.sqlite"
            changed_1 = set()
            run(db, PROFILES, FakeBoards(), sources=(), extra_boards={"epflip": ("EPFL IP", lambda _: iter([inline]))},
                changed_keys=changed_1)
            self.assertEqual(changed_1, {"epflip:101"})

            changed_2 = set()
            run(db, PROFILES, FakeBoards(), sources=(), extra_boards={"epflip": ("EPFL IP", lambda _: iter([inline]))},
                changed_keys=changed_2)
            self.assertEqual(changed_2, set())

            changed_3 = set()
            updated = replace(inline, body="Build Python ML & LLM pipelines in Lausanne (updated).")
            run(db, PROFILES, FakeBoards(), sources=(), extra_boards={"epflip": ("EPFL IP", lambda _: iter([updated]))},
                changed_keys=changed_3)
            self.assertEqual(changed_3, {"epflip:101"})

        rss_bare_amp = (
            '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            '<item><title>01 Dec 2026 - Research & Data Assistant</title>'
            '<description>EPFL & UniGE - Computer Science</description>'
            '<link>https://www.myscience.ch/jobs/id71001-ra-data</link></item></channel></rss>'
        )
        client = FakeBoards()
        with patch.object(client, "get", side_effect=[rss_bare_amp]):
            item, = myscience(client)
            self.assertEqual(item.title, "Research & Data Assistant")
            self.assertEqual(item.employer, "EPFL & UniGE")

    def test_claude_routine_webhook_headers_idempotent_import_and_one_time_alert(self):
        from llm_judge import import_claude_judgments, trigger_claude_routine
        from notifier import format_digest

        captured = {}

        class FakeResp:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=0):
            captured["url"] = req.full_url
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return FakeResp()

        with patch("llm_judge.urlopen", side_effect=fake_urlopen):
            ok, status = trigger_claude_routine(
                "https://api.anthropic.com/v1/claude_code/routines/trig_1/fire",
                "sk-ant-oat01-test",
                {"text": "Review 5 postings"},
            )
        self.assertTrue(ok)
        self.assertEqual(status, "HTTP 200")
        self.assertEqual(captured["headers"]["anthropic-beta"], "experimental-cc-routine-2026-04-01")
        self.assertEqual(captured["headers"]["anthropic-version"], "2023-06-01")
        self.assertEqual(captured["headers"]["authorization"], "Bearer sk-ant-oat01-test")
        self.assertEqual(captured["body"], {"text": "Review 5 postings"})

        # Idempotent Claude import + one-time Telegram alert
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs.sqlite"
            claude_out = Path(tmp) / "claude_judgments.json"
            verdict_item = {
                "posting_key": "elca:2916",
                "version": "v1",
                "internship": {"tier": "strong", "score": 95, "language_ok": "yes",
                               "reason": "Strong match.", "hr_question": "10 months?"},
                "part_time": {"tier": "reject", "score": 10, "language_ok": "yes", "reason": "Full-time.", "hr_question": ""},
                "extracted": {"languages_required": "EN", "seniority": "intern", "min_years": 0,
                              "phd_required": False, "permit_restriction": "", "work_mode": "hybrid"},
                "deep_notes": "Highlight MLflow + BM25+LLM.",
            }
            claude_out.write_text(json.dumps({
                "profile_hash": "ph1", "cv_hash": "ch1", "model": "claude-cloud-routine",
                "evaluations": [verdict_item],
            }), encoding="utf-8")
            with closing(sqlite3.connect(db)) as conn:
                v_first = set()
                self.assertEqual(import_claude_judgments(conn, claude_out, imported_versions=v_first), 1)
                self.assertEqual(v_first, {"v1"})
                v_second = set()
                self.assertEqual(import_claude_judgments(conn, claude_out, imported_versions=v_second), 0)
                self.assertEqual(v_second, set())

        job = Posting("elca", "2916", "AI Intern", "ELCA", "Pully, CH", "https://example.com/2916", "", body="Python")
        results = {"ELCA": ("checked", [(job, assess(job, PROFILES))], 0, "")}
        judgments = {("v1", "claude"): ("claude-cloud-routine", verdict_item)}

        # Newly imported Claude verdict alerts even when posting itself wasn't newly scraped in this run.
        chunks_new, note_new = format_digest(
            "2026-12-01T13:17:00+00:00", results, judgments=judgments, version_by_key={"elca:2916": "v1"},
            changed_keys={"other:999"}, claude_imported=1, claude_imported_versions={"v1"},
        )
        self.assertTrue(note_new)
        self.assertIn("🧠Claude", chunks_new[0])

        # Subsequent quiet hourly run does NOT re-alert the already-imported Claude verdict!
        chunks_quiet, note_quiet = format_digest(
            "2026-12-01T14:17:00+00:00", results, judgments=judgments, version_by_key={"elca:2916": "v1"},
            changed_keys={"other:999"}, claude_imported=0, claude_imported_versions=set(),
        )
        self.assertFalse(note_quiet)
        self.assertNotIn("🧠Claude", chunks_quiet[0])

    def test_codex_pr_markdown_extraction_import_override_and_telegram_badge(self):
        from llm_judge import (
            JUDGE_SCHEMA,
            effective_judgment,
            export_claude_queue,
            extract_judgments_from_markdown,
            get_cached_judgments,
            import_claude_judgments,
            save_judgment,
        )
        from notifier import format_digest

        # Placeholder schema from AGENTS.md must NOT be mistaken for real evaluations.
        placeholder_md = '```json\n{"profile_hash":"<exact>","cv_hash":"<exact>","evaluations":[{"version":"<copy>","internship":{"tier":"strong"},"part_time":{"tier":"reject"}}]}\n```'
        self.assertIsNone(extract_judgments_from_markdown(placeholder_md))

        # Real Codex PR review comment containing prose + fenced JSON block.
        codex_md = (
            "Here is my Tier-2 Deep Career Judge evaluation for the queued postings:\n\n"
            "```json\n"
            + json.dumps({
                "generated_at": "2026-12-01T12:15:00+00:00",
                "profile_hash": "8e3225feeb0023a9",
                "cv_hash": "3edacfa0898d865c",
                "provider": "codex",
                "model": "codex-pr-review",
                "evaluations": [{
                    "posting_key": "swissquote:744000161480658",
                    "version": "996fafb991108aa0",
                    "internship": {"tier": "strong", "score": 96, "language_ok": "yes",
                                   "reason": "Direct MLOps + LLM platform fit in Gland.",
                                   "hr_question": "Can this start in July 2027 for 10 months?"},
                    "part_time": {"tier": "worth_discussing", "score": 68, "language_ok": "yes",
                                  "reason": "Full-time intern; check 15h/wk spring option.",
                                  "hr_question": "Is a 15h/wk spring part-time ramp possible?"},
                    "extracted": {"languages_required": "English", "seniority": "intern", "min_years": 0,
                                  "phd_required": False, "permit_restriction": "", "work_mode": "hybrid"},
                    "deep_notes": "Highlight MLflow + CI/CD + BM25+LLM reranking; confirm 10-month university internship credit.",
                }],
            })
            + "\n```\n"
        )
        extracted = extract_judgments_from_markdown(codex_md)
        self.assertIsNotNone(extracted)
        self.assertEqual(extracted["provider"], "codex")
        self.assertEqual(len(extracted["evaluations"]), 1)

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs.sqlite"
            codex_file = Path(tmp) / "codex_judgments.json"
            codex_file.write_text(json.dumps(extracted), encoding="utf-8")
            with closing(sqlite3.connect(db)) as conn:
                conn.executescript(JUDGE_SCHEMA)
                save_judgment(conn, "996fafb991108aa0", "8e3225feeb0023a9", "3edacfa0898d865c", "gemini", "gemini-3.5-flash-lite", {
                    "internship": {"tier": "strong", "score": 90, "language_ok": "yes", "reason": "Gemini", "hr_question": ""},
                    "part_time": {"tier": "reject", "score": 20, "language_ok": "yes", "reason": "No", "hr_question": ""},
                })
                imported_versions = set()
                self.assertEqual(import_claude_judgments(conn, codex_file, imported_versions=imported_versions), 1)
                self.assertEqual(imported_versions, {"996fafb991108aa0"})
                # Re-importing the exact same file is a no-op.
                self.assertEqual(import_claude_judgments(conn, codex_file), 0)
                cached = get_cached_judgments(conn, ["996fafb991108aa0"], "8e3225feeb0023a9", "3edacfa0898d865c")
                provider, model, verdict = effective_judgment(cached, "996fafb991108aa0")
                self.assertEqual((provider, model, verdict["internship"]["score"]), ("codex", "codex-pr-review", 96))

                # Already Codex-reviewed item is NOT re-queued for Tier-2.
                job = Posting("swissquote", "744000161480658", "MLOps Engineer Intern", "Swissquote", "Gland, ch",
                              "https://jobs.smartrecruiters.com/Swissquote/744000161480658", "", body="MLflow Python LLM")
                q_path = Path(tmp) / "queue.json"
                queued = export_claude_queue([(job, assess(job, PROFILES), "996fafb991108aa0")], cached, PROFILES, "3edacfa0898d865c", q_path)
                self.assertEqual(queued, 0)

                # Telegram digest displays 🧠Codex once when newly imported.
                results = {"Swissquote": ("checked", [(job, assess(job, PROFILES))], 0, "")}
                chunks, noteworthy = format_digest(
                    "2026-12-01T13:17:00+00:00", results, judgments=cached,
                    version_by_key={"swissquote:744000161480658": "996fafb991108aa0"},
                    changed_keys={"other:1"}, claude_imported=1, claude_imported_versions=imported_versions,
                )
                self.assertTrue(noteworthy)
                self.assertIn("🧠Codex", chunks[0])
                self.assertIn("Highlight MLflow", chunks[0])

    def test_gemini_4_hydrogen_high_tier2_deep_judge_and_telegram_formatting(self):
        from llm_judge import (
            JUDGE_SCHEMA,
            GeminiJudge,
            deep_judge_postings,
            effective_judgment,
            profile_digest,
            save_judgment,
        )
        from notifier import format_digest

        captured = {}

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({
                    "candidates": [{
                        "content": {
                            "parts": [
                                {"thought": True, "text": "Deep audit reasoning..."},
                                {"text": json.dumps({"evaluations": [{
                                    "posting_key": "swissquote:2",
                                    "internship": {"tier": "strong", "score": 94, "language_ok": "yes",
                                                   "reason": "Direct MLOps + LLM internship in Gland.",
                                                   "hr_question": "Can this start Jul 2027 for 10 months?"},
                                    "part_time": {"tier": "stretch", "score": 45, "language_ok": "yes",
                                                  "reason": "Full-time 100% internship.", "hr_question": ""},
                                    "extracted": {"languages_required": "English", "seniority": "intern", "min_years": 0,
                                                  "phd_required": False, "permit_restriction": "", "work_mode": "hybrid"},
                                    "deep_notes": "Highlight 2y MLflow+CI/CD DS + BM25/LLM RA; confirm 10m internship extension.",
                                }]})},
                            ]
                        }
                    }]
                }).encode("utf-8")

        def fake_urlopen(req, timeout=0):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeResp()

        j_old = Posting("elca", "1", "AI Intern Old", "ELCA", "Pully, CH", "https://example.com/1", "", body="Python LLM")
        j_new = Posting("swissquote", "2", "MLOps Intern New", "Swissquote", "Gland, CH", "https://example.com/2", "", body="Python MLflow LLM")
        p_hash = profile_digest(PROFILES)
        cv_profile = {"languages": {"english": "C1", "french": "B1"}}
        cv_hash = "cvhash1234567890"

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs.sqlite"
            with closing(sqlite3.connect(db)) as conn:
                conn.executescript(JUDGE_SCHEMA)
                t1_old = {"internship": {"tier": "strong", "score": 98, "language_ok": "yes", "reason": "Old", "hr_question": ""},
                          "part_time": {"tier": "reject", "score": 10, "language_ok": "yes", "reason": "No", "hr_question": ""}}
                t1_new = {"internship": {"tier": "strong", "score": 88, "language_ok": "yes", "reason": "New", "hr_question": ""},
                          "part_time": {"tier": "reject", "score": 15, "language_ok": "yes", "reason": "No", "hr_question": ""}}
                save_judgment(conn, "v_old", p_hash, cv_hash, "gemini", "gemini-3.5-flash-lite", t1_old)
                save_judgment(conn, "v_new", p_hash, cv_hash, "gemini", "gemini-4-hydrogen", t1_new)
                cached = {
                    ("v_old", "gemini"): ("gemini-3.5-flash-lite", t1_old),
                    ("v_new", "gemini"): ("gemini-4-hydrogen", t1_new),
                }
                items = [
                    (j_old, assess(j_old, PROFILES), "v_old"),
                    (j_new, assess(j_new, PROFILES), "v_new"),
                ]
                judge = GeminiJudge("test-key")
                # Even though j_old has higher score (98 vs 88), changed_keys prioritizes j_new first!
                with patch("llm_judge.urlopen", side_effect=fake_urlopen):
                    cached, stats = deep_judge_postings(
                        conn, items, cached, PROFILES, cv_profile, cv_hash,
                        judge=judge, changed_keys={"swissquote:2"}, max_calls=1, batch_size=1, pause_seconds=0,
                    )
                self.assertEqual(stats["deep_judged"], 1)
                self.assertEqual(stats["deep_remaining"], 1)
                self.assertIn("/models/gemini-4-hydrogen:generateContent", captured["url"])
                self.assertEqual(captured["body"]["generationConfig"]["thinkingConfig"], {"thinkingLevel": "high"})
                self.assertIn("deep_notes", captured["body"]["generationConfig"]["responseSchema"]["properties"]["evaluations"]["items"]["required"])
                self.assertGreaterEqual(captured["timeout"], 120)

                provider, model, verdict = effective_judgment(cached, "v_new")
                self.assertEqual((provider, model, verdict["internship"]["score"]), ("gemini_deep", "gemini-4-hydrogen:high", 94))

                # Telegram alerts with 🧠H4 + deep_notes when changed, and stays silent on quiet runs!
                results = {"Swissquote": ("checked", [(j_new, assess(j_new, PROFILES))], 1, "")}
                chunks_new, note_new = format_digest(
                    "2026-12-01T19:30:00+00:00", results, judgments=cached,
                    version_by_key={"swissquote:2": "v_new"}, changed_keys={"swissquote:2"},
                    judge_stats={"judged_now": 1, "cached": 1, **stats},
                )
                self.assertTrue(note_new)
                self.assertIn("🧠H4", chunks_new[0])
                self.assertIn("Highlight 2y MLflow", chunks_new[0])
                self.assertIn("T2 H4: +1", chunks_new[0])

                chunks_quiet, note_quiet = format_digest(
                    "2026-12-01T20:30:00+00:00", results, judgments=cached,
                    version_by_key={"swissquote:2": "v_new"}, changed_keys={"other:99"},
                    judge_stats={"judged_now": 0, "cached": 2, "deep_judged": 0, "deep_cached": 1},
                )
                self.assertFalse(note_quiet)
                self.assertNotIn("🧠H4", chunks_quiet[0])

    def test_tracker_sheet_creates_tabs_preserves_human_columns_and_detects_closed(self):
        from tracker_sheet import (
            ALL_HEADERS,
            read_tracker_state,
            sync_tracker_sheet,
        )

        class FakeSheetsClient:
            def __init__(self):
                self.tabs = {"Profiles": 0}
                self.row_counts = {"Profiles": 1000}
                self.grid = {"Profiles": [["Profile", "Criterion", "Value"]]}
                self.spreadsheet_requests = []
                self.value_updates = []
                self._next_id = 10

            def get_spreadsheet_tabs(self):
                return dict(self.tabs), dict(self.row_counts)

            def get_values(self, cell_range, *, render_option="FORMATTED_VALUE"):
                tab = cell_range.split("!", 1)[0].strip("'")
                rows = self.grid.get(tab, [])
                # Simulate Google Sheets stripping leading text-escape apostrophes on read.
                out = []
                for r in rows:
                    out.append([v[1:] if isinstance(v, str) and v.startswith("'") else v for v in r])
                return out

            def batch_update_spreadsheet(self, requests):
                self.spreadsheet_requests.extend(requests)
                replies = []
                for req in requests:
                    if "addSheet" in req:
                        title = req["addSheet"]["properties"]["title"]
                        sid = self._next_id
                        self._next_id += 1
                        self.tabs[title] = sid
                        self.row_counts[title] = 1000
                        self.grid[title] = []
                        replies.append({"addSheet": {"properties": {"title": title, "sheetId": sid, "gridProperties": {"rowCount": 1000}}}})
                    else:
                        replies.append({})
                return {"replies": replies}

            def batch_update_values(self, value_ranges, *, value_input_option="USER_ENTERED"):
                self.value_updates.extend(value_ranges)
                for vr in value_ranges:
                    tab, a1 = vr["range"].split("!", 1)
                    tab = tab.strip("'")
                    start = a1.split(":", 1)[0]
                    col_letters = "".join(ch for ch in start if ch.isalpha())
                    row_idx = int("".join(ch for ch in start if ch.isdigit())) - 1
                    col_idx = 0
                    for ch in col_letters:
                        col_idx = col_idx * 26 + (ord(ch.upper()) - ord("A") + 1)
                    col_idx -= 1
                    rows = self.grid.setdefault(tab, [])
                    for offset, vals in enumerate(vr["values"]):
                        r = row_idx + offset
                        while len(rows) <= r:
                            rows.append([])
                        while len(rows[r]) < col_idx + len(vals):
                            rows[r].append("")
                        for c_off, val in enumerate(vals):
                            rows[r][col_idx + c_off] = val
                return {}

        p_sq = Posting("swissquote", "1", "MLOps Intern", "Swissquote", "Gland, CH", "https://sq.ch/1", "", body="Python")
        p_elca = Posting("elca", "2", "AI Intern", "=ELCA Lab", "Pully, CH", "https://elca.ch/2", "", body="LLM")
        p_lo = Posting("lombardodier", "3", "GenAI Intern", "Lombard Odier", "Geneva", "https://lo.ch/3", "", body="RAG")
        p_dup = Posting("jseek", "4", "GenAI Intern", "Lombard Odier", "Geneva", "https://jseek.co/4", "", body="RAG")
        p_rej = Posting("csem", "5", "HR Assistant", "CSEM", "Neuchatel", "https://csem.ch/5", "", body="Admin")

        verdicts = {
            ("v1", "gemini_deep"): ("gemini-4-hydrogen:high", {
                "internship": {"tier": "strong", "score": 95, "language_ok": "yes", "reason": "Direct MLOps match.", "hr_question": "10m Jul 2027?"},
                "part_time": {"tier": "reject", "score": 20, "language_ok": "yes", "reason": "Full time.", "hr_question": ""},
                "deep_notes": "Highlight MLflow + CI/CD.",
            }),
            ("v2", "gemini"): ("gemini-4-hydrogen", {
                "internship": {"tier": "worth_discussing", "score": 78, "language_ok": "stretch_fr", "reason": "+Good NLP fit.", "hr_question": "English ok?"},
                "part_time": {"tier": "strong", "score": 84, "language_ok": "yes", "reason": "15h RA possible.", "hr_question": "15h/wk?"},
            }),
            ("v3", "gemini"): ("gemini-4-hydrogen", {
                "internship": {"tier": "strong", "score": 92, "language_ok": "yes", "reason": "GenAI RAG.", "hr_question": "10m?"},
                "part_time": {"tier": "reject", "score": 10, "language_ok": "yes", "reason": "No.", "hr_question": ""},
            }),
            ("v4", "gemini"): ("gemini-4-hydrogen", {
                "internship": {"tier": "strong", "score": 90, "language_ok": "yes", "reason": "Syndicated copy.", "hr_question": ""},
                "part_time": {"tier": "reject", "score": 10, "language_ok": "yes", "reason": "No.", "hr_question": ""},
            }),
            ("v5", "gemini"): ("gemini-4-hydrogen", {
                "internship": {"tier": "reject", "score": 15, "language_ok": "yes", "reason": "HR role.", "hr_question": ""},
                "part_time": {"tier": "reject", "score": 15, "language_ok": "yes", "reason": "HR role.", "hr_question": ""},
            }),
        }
        vmap = {"swissquote:1": "v1", "elca:2": "v2", "lombardodier:3": "v3", "jseek:4": "v4", "csem:5": "v5"}
        dates = {k: ("2026-11-30T10:00:00+00:00", "2026-12-01T12:00:00+00:00") for k in vmap}
        raw_run1 = {
            "Swissquote": ("checked", [(p_sq, {})], 1, ""),
            "ELCA": ("checked", [(p_elca, {})], 1, ""),
            "Lombard Odier": ("checked", [(p_lo, {})], 1, ""),
            "jseek.co Romandie": ("checked", [(p_dup, {})], 1, ""),
            "CSEM": ("checked", [(p_rej, {})], 1, ""),
        }

        client = FakeSheetsClient()
        state1 = read_tracker_state(client)
        res1 = sync_tracker_sheet(
            client, state1,
            canonical_results=raw_run1, raw_results=raw_run1,
            judgments=verdicts, version_by_key=vmap, posting_dates=dates,
            stamp="2026-12-01T12:00:00+00:00",
        )
        self.assertEqual(res1["tabs"]["Internship"], {"added": 4, "updated": 0, "closed": 0})
        self.assertEqual(res1["tabs"]["Part-time"], {"added": 1, "updated": 0, "closed": 0})
        self.assertEqual(client.grid["Internship"][0], list(ALL_HEADERS))
        # Row 2 (highest score + H4 + GEM) is Swissquote
        sq_row = client.grid["Internship"][1]
        self.assertEqual(sq_row[0], "New")
        self.assertEqual(sq_row[4:11], ["Open", "strong", 95, "H4", "Yes", "Swissquote", '=HYPERLINK("https://sq.ch/1", "MLOps Intern")'])
        self.assertEqual(sq_row[14], "Highlight MLflow + CI/CD.")
        self.assertEqual(sq_row[16], "'2026-11-30")
        # Formula injection escaped on Employer ('=ELCA Lab) and Reason ('+Good NLP fit.)
        elca_row = next(r for r in client.grid["Internship"][1:] if r[19] == "elca:2")
        self.assertTrue(elca_row[9].startswith("'="))
        self.assertTrue(elca_row[13].startswith("'+"))

        # Simulate user editing A:D manually in Google Sheets!
        sq_row[0] = "Shortlist"
        sq_row[3] = "Ask about internship credit"
        elca_row[0] = "Ignored"

        # Run 2: Swissquote returns 0 active jobs (checked!), Lombard Odier has a list error (must NOT close!),
        # jseek:4 is shadowed as a Duplicate, and elca:2 is completely unchanged.
        client.value_updates.clear()
        raw_run2 = {
            "Swissquote": ("checked", [], 0, ""),
            "ELCA": ("checked", [(p_elca, {})], 0, ""),
            "Lombard Odier": ("list error", [], 0, "HTTP 503"),
            "jseek.co Romandie": ("checked", [(p_dup, {})], 0, ""),
        }
        canon_run2 = {
            "Swissquote": ("checked", [], 0, ""),
            "ELCA": ("checked", [(p_elca, {})], 0, ""),
            "Lombard Odier": ("list error", [], 0, "HTTP 503"),
            "jseek.co Romandie": ("checked", [], 0, ""),
        }
        state2 = read_tracker_state(client)
        res2 = sync_tracker_sheet(
            client, state2,
            canonical_results=canon_run2, raw_results=raw_run2,
            judgments=verdicts, version_by_key=vmap, posting_dates=dates,
            stamp="2026-12-01T13:00:00+00:00",
            shadowed_keys={"jseek:4"},
        )
        # Zero writes touch human columns A:D on existing rows!
        for upd in client.value_updates:
            self.assertNotIn("!A", upd["range"])
        # Unchanged ELCA row produced 0 spurious updates!
        self.assertEqual(res2["tabs"]["Internship"], {"added": 0, "updated": 0, "closed": 2})
        self.assertEqual(client.grid["Internship"][1][0], "Shortlist")
        self.assertEqual(client.grid["Internship"][1][3], "Ask about internship credit")
        self.assertEqual(client.grid["Internship"][1][4], "Closed")
        # Shortlisted Swissquote closure is flagged!
        self.assertEqual(res2["closed_shortlist"], [("Internship", "Swissquote", "MLOps Intern", "https://sq.ch/1")])
        # Lombard Odier stayed Open despite list error!
        lo_row = next(r for r in client.grid["Internship"][1:] if r[19] == "lombardodier:3")
        self.assertEqual(lo_row[4], "Open")
        # Shadowed aggregator posting flipped to Duplicate!
        dup_row = next(r for r in client.grid["Internship"][1:] if r[19] == "jseek:4")
        self.assertEqual(dup_row[4], "Duplicate")

    def test_tracker_feedback_loop_prioritizes_shortlist_skips_ignored_and_suppresses_telegram(self):
        from llm_judge import (
            JUDGE_SCHEMA,
            GeminiJudge,
            deep_judge_postings,
            profile_digest,
            save_judgment,
        )
        from notifier import format_digest
        from tracker_sheet import ExistingTrackerRow, TrackerState

        state = TrackerState(
            rows_by_track={
                "internship": {
                    "elca:1": ExistingTrackerRow(2, "elca:1", "ignored", "Open", "2026-12-01", ()),
                    "swissquote:2": ExistingTrackerRow(3, "swissquote:2", "shortlist", "Open", "2026-12-01", ()),
                    "pictet:3": ExistingTrackerRow(4, "pictet:3", "applied", "Open", "2026-12-01", ()),
                },
                "part_time": {},
            },
            status_by_track={
                "internship": {"elca:1": "ignored", "swissquote:2": "shortlist", "pictet:3": "applied"},
                "part_time": {},
            },
            sheet_ids_by_tab={"Internship": 1, "Part-time": 2},
            row_counts_by_tab={"Internship": 1000, "Part-time": 1000},
            existing_headers_by_tab={"Internship": True, "Part-time": True},
        )

        self.assertEqual(state.priority_keys(), {"swissquote:2"})
        # Applied is NOT skipped for Tier-2 (useful for interview prep); Ignored IS skipped!
        self.assertEqual(state.ignored_keys_for_tier2(), {"elca:1"})
        # Both Ignored and Applied suppress Telegram re-alerts!
        self.assertEqual(state.suppressed_by_track()["internship"], {"elca:1", "pictet:3"})

        sent_keys = []

        class FakeDeepJudge(GeminiJudge):
            def evaluate_deep_batch(self, cv_profile, profiles, batch, *, model="gemini-4-hydrogen", thinking_level="high"):
                sent_keys.extend(f"{p.source}:{p.posting_id}" for p, _ in batch)
                return f"{model}:{thinking_level}", {
                    f"{p.source}:{p.posting_id}": {
                        "internship": {"tier": "strong", "score": 91, "language_ok": "yes", "reason": "Deep ok", "hr_question": ""},
                        "part_time": {"tier": "reject", "score": 10, "language_ok": "yes", "reason": "No", "hr_question": ""},
                        "deep_notes": "Strong match.",
                    }
                    for p, _ in batch
                }

        p_ign = Posting("elca", "1", "AI Intern Ignored", "ELCA", "Pully, CH", "https://elca.ch/1", "", body="Python LLM")
        p_short = Posting("swissquote", "2", "ML Intern Shortlist", "Swissquote", "Gland, CH", "https://sq.ch/2", "", body="Python ML")
        p_new = Posting("pictet", "3", "Quant Intern New", "Pictet", "Geneva, CH", "https://pictet.ch/3", "", body="Python quant")
        p_hash = profile_digest(PROFILES)
        cv_hash = "cvhash1234567890"
        t1_high = {"internship": {"tier": "strong", "score": 98, "language_ok": "yes", "reason": "High", "hr_question": ""},
                   "part_time": {"tier": "reject", "score": 10, "language_ok": "yes", "reason": "No", "hr_question": ""}}
        t1_mid = {"internship": {"tier": "strong", "score": 82, "language_ok": "yes", "reason": "Mid", "hr_question": ""},
                  "part_time": {"tier": "reject", "score": 10, "language_ok": "yes", "reason": "No", "hr_question": ""}}

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs.sqlite"
            with closing(sqlite3.connect(db)) as conn:
                conn.executescript(JUDGE_SCHEMA)
                for v, t1 in (("v1", t1_high), ("v2", t1_mid), ("v3", t1_high)):
                    save_judgment(conn, v, p_hash, cv_hash, "gemini", "gemini-4-hydrogen", t1)
                cached = {("v1", "gemini"): ("gemini-4-hydrogen", t1_high),
                          ("v2", "gemini"): ("gemini-4-hydrogen", t1_mid),
                          ("v3", "gemini"): ("gemini-4-hydrogen", t1_high)}
                items = [
                    (p_ign, assess(p_ign, PROFILES), "v1"),
                    (p_short, assess(p_short, PROFILES), "v2"),
                    (p_new, assess(p_new, PROFILES), "v3"),
                ]
                # Even though p_new is changed_keys + higher score (98 vs 82), Shortlist p_short runs FIRST,
                # and Ignored p_ign is completely skipped!
                cached, stats = deep_judge_postings(
                    conn, items, cached, PROFILES, {"languages": {"english": "C1"}}, cv_hash,
                    judge=FakeDeepJudge("k"),
                    changed_keys={"pictet:3"},
                    priority_keys=state.priority_keys(),
                    skip_keys=state.ignored_keys_for_tier2(),
                    max_calls=1, batch_size=1, pause_seconds=0,
                )
                self.assertEqual(sent_keys, ["swissquote:2"])
                self.assertEqual(stats["deep_skipped"], 1)
                self.assertEqual(stats["deep_remaining"], 1)

                # Telegram suppresses Ignored (elca:1) and Applied (pictet:3), while surfacing closed_shortlist!
                results = {
                    "ELCA": ("checked", [(p_ign, assess(p_ign, PROFILES))], 1, ""),
                    "Pictet": ("checked", [(p_new, assess(p_new, PROFILES))], 1, ""),
                }
                chunks, noteworthy = format_digest(
                    "2026-12-01T19:40:00+00:00",
                    results,
                    judgments=cached,
                    version_by_key={"elca:1": "v1", "pictet:3": "v3"},
                    changed_keys={"elca:1", "pictet:3"},
                    suppressed_by_track=state.suppressed_by_track(),
                    closed_shortlist=[("Internship", "Swissquote", "ML Intern Shortlist", "https://sq.ch/2")],
                )
                self.assertTrue(noteworthy)
                self.assertNotIn("AI Intern Ignored", chunks[0])
                self.assertNotIn("Quant Intern New", chunks[0])
                self.assertIn("Shortlisted postings closed (1)", chunks[0])
                self.assertIn("ML Intern Shortlist", chunks[0])

    def test_prune_database_keeps_strong_and_worth_forever_and_prunes_stale_non_matches(self):
        from datetime import datetime, timezone
        from job_search import SCHEMA as MAIN_SCHEMA
        from llm_judge import JUDGE_SCHEMA, save_judgment
        from vacancy_archive import SCHEMA as ARCHIVE_SCHEMA, prune_database

        now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
        old_ts = "2026-11-15T10:00:00+00:00"
        mid_ts = "2026-12-01T10:00:00+00:00"
        new_ts = "2026-12-20T10:00:00+00:00"

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs.sqlite"
            with closing(sqlite3.connect(db)) as conn:
                conn.executescript(MAIN_SCHEMA + ARCHIVE_SCHEMA + JUDGE_SCHEMA)
                with conn:
                    conn.execute("INSERT INTO runs(id, started_at) VALUES (1, ?), (2, ?), (3, ?)", (old_ts, mid_ts, new_ts))
                    conn.execute("INSERT INTO archive_profiles VALUES (1, '{}'), (2, '{}'), (3, '{}')")
                    conn.execute("INSERT INTO source_checks VALUES (1, 'swissquote', 'checked', 1, 1, 0, '')")
                    rows = [
                        # 1. Closed 35 days ago, strong internship -> KEEP FOREVER
                        ("swissquote", "keep_strong", "ML Intern", "https://sq/1", "Gland", old_ts, old_ts, "MLOps", "v_strong"),
                        # 2. Closed 35 days ago, worth_discussing part_time -> KEEP FOREVER
                        ("unige", "keep_worth", "Student RA", "https://unige/2", "Geneva", old_ts, old_ts, "15h RA", "v_worth"),
                        # 3. Closed 35 days ago, Tier-1 strong downgraded by Tier-2 H4 to reject -> DELETE!
                        ("nestle", "drop_downgraded", "Marketing Intern", "https://n/3", "Vevey", old_ts, old_ts, "Marketing", "v_down"),
                        # 4. Closed 35 days ago, unjudged clinical nurse -> DELETE!
                        ("hug", "drop_nurse", "Nurse", "https://hug/4", "Geneva", old_ts, old_ts, "Clinical", "v_nurse"),
                        # 5. Still active today, reject -> KEEP posting/version/judgment, collapse duplicate obs!
                        ("ey", "live_reject", "Tax Partner", "https://ey/5", "Geneva", old_ts, new_ts, "Tax", "v_live_rej"),
                        # 6. Closed 35 days ago, unjudged but protected via tracker_state -> KEEP FOREVER!
                        ("elca", "keep_tracker", "Special Role", "https://elca/6", "Pully", old_ts, old_ts, "Role", "v_track"),
                    ]
                    for src, pid, title, url, loc, fs, ls, body, ver in rows:
                        conn.execute("INSERT INTO postings VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (src, pid, title, url, loc, fs, ls, body))
                        conn.execute("INSERT INTO posting_details VALUES (?, ?, 'sig', ?, '{}')", (src, pid, ls))
                        conn.execute("INSERT INTO archive_versions VALUES (?, ?, ?, ?, '{}', '[]')", (ver, src, pid, fs))
                        conn.execute("INSERT INTO archive_observations VALUES (1, ?, ?, ?, '{}', '[]')", (src, pid, ver))
                    # Duplicate unchanged hourly observations for live_reject across runs 1, 2, 3
                    conn.execute("INSERT INTO archive_observations VALUES (2, 'ey', 'live_reject', 'v_live_rej', '{}', '[]')")
                    conn.execute("INSERT INTO archive_observations VALUES (3, 'ey', 'live_reject', 'v_live_rej', '{}', '[]')")

                    save_judgment(conn, "v_strong", "ph", "ch", "gemini", "m",
                                  {"internship": {"tier": "strong", "score": 92}, "part_time": {"tier": "reject", "score": 10}})
                    save_judgment(conn, "v_worth", "ph", "ch", "gemini", "m",
                                  {"internship": {"tier": "reject", "score": 10}, "part_time": {"tier": "worth_discussing", "score": 76}})
                    save_judgment(conn, "v_down", "ph", "ch", "gemini", "m",
                                  {"internship": {"tier": "strong", "score": 85}, "part_time": {"tier": "reject", "score": 10}})
                    save_judgment(conn, "v_down", "ph", "ch", "gemini_deep", "gemini-4-hydrogen:high",
                                  {"internship": {"tier": "reject", "score": 25}, "part_time": {"tier": "reject", "score": 10}})
                    save_judgment(conn, "v_live_rej", "ph", "ch", "gemini", "m",
                                  {"internship": {"tier": "reject", "score": 15}, "part_time": {"tier": "reject", "score": 15}})

                stats = prune_database(conn, retention_days=14, protected_keys={"elca:keep_tracker"}, now=now)
                self.assertEqual(stats["protected_postings"], 3)
                self.assertEqual(stats["postings_deleted"], 2)
                self.assertEqual(stats["versions_deleted"], 2)
                self.assertEqual(stats["judgments_deleted"], 2)  # both T1 + T2 rows for v_down

                remaining_postings = {
                    f"{s}:{p}" for s, p in conn.execute("SELECT source, posting_id FROM postings")
                }
                self.assertEqual(
                    remaining_postings,
                    {"swissquote:keep_strong", "unige:keep_worth", "ey:live_reject", "elca:keep_tracker"},
                )
                # live_reject collapsed its redundant run-1 and run-2 duplicate observations while keeping run 3 (latest)
                live_obs = [
                    r[0] for r in conn.execute(
                        "SELECT run_id FROM archive_observations WHERE source='ey' AND posting_id='live_reject' ORDER BY run_id"
                    )
                ]
                self.assertEqual(live_obs, [3])
                # live_reject kept its cached reject judgment so Gemini won't re-judge it
                remaining_judgments = {r[0] for r in conn.execute("SELECT DISTINCT version FROM llm_judgments")}
                self.assertEqual(remaining_judgments, {"v_strong", "v_worth", "v_live_rej"})
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])


if __name__ == "__main__":
    unittest.main()
