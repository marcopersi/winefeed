import os
import sqlite3
import tempfile
import time
import unittest

import wine_match
from wine_match import resolve_stable_key, suggest_wines


def _make_db(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE wines (
            id INTEGER PRIMARY KEY, stable_key TEXT, canonical_name TEXT,
            producer TEXT, region TEXT);
        CREATE TABLE lots (
            wine_ref_id INTEGER, vintage_final INTEGER, lot_kind TEXT,
            vintage_status TEXT, sold INTEGER, price_per_bottle_eur REAL,
            price_kind TEXT, bottle_size_dl REAL, lot_date TEXT);
    """)
    conn.execute(
        "INSERT INTO wines VALUES (1, 'sk-margaux', 'Château Margaux',"
        " 'Château Margaux', 'Margaux')")
    conn.execute(
        "INSERT INTO wines VALUES (2, 'sk-montrose', 'Château Montrose',"
        " 'Château Montrose', 'Saint-Estèphe')")
    conn.execute(
        "INSERT INTO wines VALUES (3, 'sk-lynch-bages', 'Château Lynch-Bages',"
        " 'Château Lynch-Bages', 'Pauillac')")
    # Adversarial rows modeled on the real wines table (confirmed via a
    # 50-lot spot-check against it, 2026-12-19): many real rows are a
    # bare region/classification fragment with no producer, or a single
    # historical multi-lot record whose canonical_name concatenates
    # several different châteaux -- both can contain the query's own
    # tokens as a pure subset without being the right wine at all.
    conn.execute(
        "INSERT INTO wines VALUES (5, 'sk-region-only',"
        " 'Saint-Estèphe, 2ème grand cru classé', NULL, 'Saint-Estèphe')")
    conn.execute(
        "INSERT INTO wines VALUES (6, 'sk-multiwine-blob',"
        " '1 B CHÂTEAU MONTROSE - 1995 - GCC2 Saint-Estèphe 1 B CHÂTEAU"
        " PALMER - 1996 - GCC3 Margaux 1 B CHÂTEAU LYNCH-BAGES - 2000 -"
        " GCC5 Pauillac', NULL, NULL)")
    # Classification jargon ("ac"/"mc"/"grand"/"cru"/"classé"/ordinals)
    # is near-universal across the real table's 370k+ rows -- a 5-row
    # fixture would make it look artificially RARE (high IDF) instead,
    # the opposite of its real-world distribution and exactly what
    # would make the adversarial rows above win for the wrong reason.
    # These extra, unrelated classified-growth rows spread that jargon
    # across enough rows to realistically dilute its weight.
    filler = [
        ("Château Léoville Las Cases", "St. Julien", "2ème"),
        ("Château Ducru-Beaucaillou", "St. Julien", "2ème"),
        ("Château Pichon Longueville Baron", "Pauillac", "2ème"),
        ("Château Lafite Rothschild", "Pauillac", "1er"),
        ("Château Haut-Brion", "Pessac-Léognan", "1er"),
        ("Château Cos d'Estournel", "St. Estèphe", "2ème"),
        ("Château Léoville Poyferré", "St. Julien", "2ème"),
    ]
    for i, (name, region, rank) in enumerate(filler, start=100):
        conn.execute(
            "INSERT INTO wines VALUES (?, ?, ?, ?, ?)",
            (i, f"sk-filler-{i}",
             f"{name}, AC/MC, {region}, {rank} grand cru classé",
             name, region))
    conn.commit()
    return conn


class TestWineMatch(unittest.TestCase):
    def setUp(self):
        wine_match._cache_key = None  # pylint: disable=protected-access
        wine_match._cache_index = None  # pylint: disable=protected-access
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
            self.db_path = tmp.name
        self.conn = _make_db(self.db_path)

    def tearDown(self):
        self.conn.close()
        os.unlink(self.db_path)

    def test_exact_text_scores_top(self):
        results = suggest_wines(self.conn, self.db_path, "Chateau Margaux",
                                 "Chateau Margaux")
        self.assertTrue(results)
        self.assertEqual(results[0].candidate.stable_key, "sk-margaux")
        self.assertEqual(results[0].score, 100.0)

    def test_results_sorted_descending(self):
        results = suggest_wines(self.conn, self.db_path, "", "Chateau Margo")
        scores = [r.score for r in results]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_no_candidate_above_threshold_returns_empty(self):
        results = suggest_wines(self.conn, self.db_path, "", "Totally Unrelated Noise Zzz")
        self.assertEqual(results, [])

    def test_classification_boilerplate_does_not_outrank_the_real_match(self):
        # Regression (confirmed real via a 50-lot spot-check of real
        # Denz catalog lots against the live wines table, 2026-12-19):
        # rapidfuzz.fuzz.token_set_ratio scored 100 whenever one token
        # set was a subset of the other, with no regard for how common
        # those tokens are -- both a bare region/classification
        # fragment (sk-region-only) and a multi-château historical
        # blob that merely CONTAINS the right château as a substring
        # (sk-multiwine-blob) could tie or beat the real, single-wine
        # match, burying/excluding the correct candidate from the
        # top-N entirely.
        #
        # The query here is built the way the FIXED Denz parser now
        # builds it (api/catalog_sources/denzauktionen.py's
        # _split_wine_header): wine/producer="Château Montrose",
        # region="Saint-Estèphe" -- WITHOUT the "AC/MC, ... 2ème grand
        # cru classé" classification jargon that used to be passed in
        # as part of the wine text. An earlier version of this test
        # (and of wine_match.py's own docstring) wrote off
        # sk-region-only outscoring the real match as an "accepted
        # residual" that no fix could close -- that was wrong: the fix
        # was upstream, in the catalog parser, not in this scorer (see
        # module docstring). With clean query text, sk-montrose is a
        # clear top-1 and both adversarial rows score well behind it.
        results = suggest_wines(
            self.conn, self.db_path,
            "Château Montrose", "Château Montrose", "Saint-Estèphe",
            top_n=5)
        self.assertTrue(results)
        self.assertEqual(results[0].candidate.stable_key, "sk-montrose")
        montrose_score = results[0].score
        for stable_key in ("sk-region-only", "sk-multiwine-blob"):
            other_score = next(
                (r.score for r in results
                 if r.candidate.stable_key == stable_key), 0.0)
            self.assertLess(other_score, montrose_score)

    def test_never_returns_more_than_top_n(self):
        results = suggest_wines(self.conn, self.db_path, "Chateau", "Chateau",
                                 top_n=1)
        self.assertLessEqual(len(results), 1)

    def test_resolve_stable_key_hit(self):
        candidate = resolve_stable_key(self.conn, "sk-montrose")
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate.wine_id, 2)

    def test_resolve_stable_key_miss(self):
        self.assertIsNone(resolve_stable_key(self.conn, "sk-does-not-exist"))

    def test_cache_invalidates_on_file_replace(self):
        # Prime the cache against the original (empty-of-new-wine) file.
        suggest_wines(self.conn, self.db_path, "", "Chateau Margaux")
        self.conn.close()

        # Build a REPLACEMENT file at a different path, then os.replace()
        # it over db_path -- this is build_db.py's own atomic-swap
        # pattern, and must change inode+mtime even though nothing about
        # the sorted input filename list (builds.id) changed.
        replacement_path = self.db_path + ".new"
        new_conn = _make_db(replacement_path)
        new_conn.execute(
            "INSERT INTO wines VALUES (4, 'sk-lafite', 'Château Lafite',"
            " 'Château Lafite', 'Pauillac')")
        new_conn.commit()
        new_conn.close()
        time.sleep(0.01)  # ensure a distinguishable mtime on fast filesystems
        os.replace(replacement_path, self.db_path)

        fresh_conn = sqlite3.connect(self.db_path)
        fresh_conn.row_factory = sqlite3.Row
        results = suggest_wines(fresh_conn, self.db_path, "", "Chateau Lafite")
        fresh_conn.close()
        self.assertTrue(results)
        self.assertEqual(results[0].candidate.stable_key, "sk-lafite")

    def test_junk_named_row_does_not_outrank_the_real_wine(self):
        # Regression (confirmed real via calibration against a real
        # past Denz auction, catalog #285, 2026-12-19): the live wines
        # table has real rows whose canonical_name is condition-note
        # junk ("OHK"/"in"/"G") left over from an upstream parsing bug
        # in some other provider, paired with a real, famous producer.
        # Before the region-as-bonus fix, these outscored the real
        # wine specifically BECAUSE they have almost no content of
        # their own to be penalized on, while the real row's own
        # region text ("Red Bordeaux") added mass the query didn't
        # share -- see suggest_wines' own comment on cand_region_bonus/
        # query_region_bonus for the mechanism and fix.
        self.conn.execute(
            "INSERT INTO wines VALUES (7, 'sk-gpl', 'Grand-Puy-Lacoste',"
            " 'Château Grand-Puy-Lacoste', 'Red Bordeaux')")
        self.conn.execute(
            "INSERT INTO wines VALUES (8, 'sk-gpl-junk-in', 'in',"
            " 'Château Grand-Puy-Lacoste', NULL)")
        self.conn.execute(
            "INSERT INTO wines VALUES (9, 'sk-gpl-junk-ohk', 'OHK',"
            " 'Château Grand-Puy-Lacoste', NULL)")
        self.conn.commit()
        results = suggest_wines(
            self.conn, self.db_path,
            "Château Grand Puy Lacoste", "Château Grand Puy Lacoste",
            "Pauillac", top_n=5)
        self.assertTrue(results)
        self.assertEqual(results[0].candidate.stable_key, "sk-gpl")
        self.assertEqual(results[0].score, 100.0)

    def test_region_matching_text_already_in_the_candidates_own_name(self):
        # Mirrored case: the catalog's own wine text often already
        # names the appellation verbatim as part of the WINE text
        # (e.g. "1er cru «Les Amoureuses»"), not as a separately typed
        # region -- and the live wines table's region column can hold
        # that exact appellation. That overlap must count as a bonus
        # on the query side too, not just the candidate side --
        # regression for a bug where the shared "matched_region" set
        # was subtracted by the CANDIDATE's base tokens before the
        # QUERY-side bonus was computed from it, silently dropping an
        # overlap that landed on the candidate's own name tokens.
        self.conn.execute(
            "INSERT INTO wines VALUES (10, 'sk-amoureuses',"
            " 'Chambolle-Musigny Les Amoureuses',"
            " 'Comte Georges de Vogüé', NULL)")
        self.conn.commit()
        results = suggest_wines(
            self.conn, self.db_path,
            "Comte Georges de Vogüé", "Les Amoureuses", "Chambolle-Musigny",
            top_n=5)
        self.assertTrue(results)
        self.assertEqual(results[0].candidate.stable_key, "sk-amoureuses")
        self.assertEqual(results[0].score, 100.0)

    def test_tie_break_prefers_more_priceable_observations(self):
        # Two candidates with IDENTICAL producer+name tokens score an
        # exact tie under _score -- confirmed real on catalog #285
        # (2026-12-19): 119/670 lots had an exact tie at the top
        # score, and without a deterministic tie-break which one
        # "wins" depends on set/dict iteration order. The candidate
        # with real market history to compare against is the more
        # useful suggestion to put first.
        self.conn.execute(
            "INSERT INTO wines VALUES (11, 'sk-twin-a', 'Twin Estate',"
            " 'Chateau Twin', NULL)")
        self.conn.execute(
            "INSERT INTO wines VALUES (12, 'sk-twin-b', 'Twin Estate',"
            " 'Chateau Twin', NULL)")
        for _ in range(5):
            self.conn.execute(
                "INSERT INTO lots VALUES (12, 2020, 'SINGLE', 'STRUCTURED',"
                " 1, 100.0, NULL, 7.5, '2020-01-01')")
        self.conn.commit()
        results = suggest_wines(
            self.conn, self.db_path, "Chateau Twin", "Twin Estate", top_n=5)
        self.assertTrue(results)
        self.assertEqual(results[0].candidate.stable_key, "sk-twin-b")


if __name__ == "__main__":
    unittest.main()
