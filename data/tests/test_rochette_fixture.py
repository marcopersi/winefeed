"""Regression fixture for the Domaine de la Rochette (Neuchâtel) wine
fragmentation, confirmed real in the live DB: searching "Domaine de la
Rochette" surfaced "Pinot Noir Les Margiles" (7 lots) and "Pinot Noir Les
Margilles" (typo, 3 lots) as separate wines rows, plus "Les Margiles 2018"
(vintage left in the name), "Pinot Noir Les Margiles (FOTO: Katalog)"
(catalog-photo pointer) and "Pinot Noir « Les Margiles »" (guillemets) each
fragmenting further -- six raw spellings across four different raw producer
strings (wermuth-sa/weinboerse/winebarrel/sylvies) for what should be one
real wine.

The critical negative test: the SAME producer's other, genuinely different
cuvees (Les Chypres, Les Rissieux, Les Virgas, Les Chanez, Vieilles Vignes)
must NOT be swept into "Les Margiles" by the fuzzy wine-name match that
makes this fix possible (confirmed real risk: token_set_ratio scores
"Pinot Noir Les Virgas"/"Les Chypres"/"Les Chanez" at 80-82 against "Pinot
Noir Les Margiles", at or above WINE_THRESHOLD=80 -- only registering each
cuvee as its own reference entry keeps them apart). Likewise a different
producer sharing the same winemaker (Domaine Ruedin, also made by Jacques
Tatasciore) must not be swept into Domaine de la Rochette.
"""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from build_db import SCHEMA  # noqa: E402
from build_wines import run as resolve_wines  # noqa: E402

# (lot_no, raw_wine, producer, vintage, raw_vintage)
MARGILES_VARIANTS = [
    ("m1", "Pinot Noir Les Margiles", "Domaine de la Rochette", None, None),
    ("m2", "Pinot Noir Les Margilles",
     "DOMAINE DE LA ROCHETTE (J. Tatasciore)", 2011, "2011"),
    ("m3", "Les Margiles 2018", "Domaine De La Rochette", 2018, "2018"),
    ("m4", "Pinot Noir Les Margiles (FOTO: Katalog)",
     "DOMAINE DE LA ROCHETTE (J. Tatasciore)", 2011, "2011"),
    ("m5", "Pinot Noir « Les Margiles »", "Domaine de la Rochette", None, None),
    ("m6", "Pinot Noir «Les Margiles»", "Jacques Tatasciore", None, None),
]

OTHER_CUVEES = [
    ("c1", "Pinot Noir Les Chypres", "Jacques Tatasciore"),
    ("c2", "Pinot Noir «Les Rissieux»", "Jacques Tatasciore"),
    ("c3", "Pinot Noir «Les Virgas»", "Jacques Tatasciore"),
    ("c4", "Pinot Noir «Les Chanez»", "Jacques Tatasciore"),
    ("c5", "Pinot Noir Vieilles Vignes", "Jacques Tatasciore"),
]

MIXED_LOTS = [
    ("x1", "Pinot Noir Les Margiles: 1x 2016, 1x 2017",
     "DOMAINE DE LA ROCHETTE (J. Tatasciore)"),
    ("x2", ". NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore, Pinot Noir,"
           " 2019. 1x Les Rissieux, 1x Les Margiles, 1x Les Chypres,"
           " 1x Les Virgas, 1x La Rochette.", ""),
]

# Same winemaker (Jacques Tatasciore), different real producer -- must not
# be swept into Domaine de la Rochette by the producer override. Also
# doubles as a packaging-noise regression case: the leading "OC." must be
# stripped same as everywhere else, without disturbing producer matching.
RUEDIN = ("r1", "OC. NEUCHÂTEL Dom. de la Ruedin, Jacques Tatasciore,"
                " Pinot Noir Les Haux, 2020.", "Domaine Ruedin", 2020, "2020")

# steinfels' own four real raw spellings for this exact wine (confirmed
# live, auction "api-*"): a bare copy (63 lots in the real archive), an
# "in 6er OC." case-marker prefix, an "OC." prefix, and an embedded
# "Schätzpreis: 900 - 1'800 CHF" estimate suffix -- each used to fragment
# into its own ``wines`` row.
STEINFELS_MARGILES_VARIANTS = [
    ("sf1", "in 6er OC. NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
            " Pinot Noir Les Margiles", ""),
    ("sf2", "NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
            " Pinot Noir Les Margiles", ""),
    ("sf3", "NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
            " Pinot Noir Les Margiles Schätzpreis: 900 - 1'800 CHF", ""),
    ("sf4", "OC. NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
            " Pinot Noir Les Margiles", ""),
]

# A combined OC marker + embedded estimate in one raw string (confirmed
# real, steinfels' own "... 1er OC Schätzpreis: 640 - 880 CHF" shape) --
# both noise shapes must be caught even though they now run at two
# different points in the pipeline (see build_wines._extract_embedded_
# estimates' docstring for why).
SF_COMBINED = ("sf5", "NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
                      " Pinot Noir Les Margiles 6er OC"
                      " Schätzpreis: 720 - 960 CHF", "")

# A condition remark immediately followed by an embedded estimate in one
# raw string -- real steinfels raw_wine text, confirmed real collision
# (1,233 steinfels lots have this shape): condition.py's own regex runs
# right-to-left from the first condition keyword to the end of the
# string, so without extracting the estimate FIRST it would silently
# swallow "Schätzpreis: 1'300 - 1'800 CHF" into condition_text along with
# the real condition note ("in, glv").
SF_CONDITION_AND_ESTIMATE = (
    "sf6", "Château Ausone  1er Cru A Saint-Emilion 1999 in, glv"
           "  2 Magnum    Schätzpreis:  1'300 - 1'800 CHF", "")

# Blank-producer "sentence" style (steinfels/weinboerse): the whole lot
# description, not just the wine name, sits in raw_wine with no separate
# producer field. Deliberately NOT unified with the MARGILES_VARIANTS
# cluster above (see test_sentence_cluster_collapses_within_itself) --
# unifying across the producer-field axis here would need extracting
# "Domaine de la Rochette" out of free text via ProducerMatcher's
# token-coverage match, which this fix intentionally avoids (confirmed
# real collision: "Tatasciore" alone also matches Domaine Ruedin, which
# shares the same winemaker; "Rochette" alone collides with several
# unrelated producers, e.g. Faiveley's "Clos Rochette").
SENTENCE_CLUSTER = [
    ("s1", "1 bottle.   NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
           "  Pinot Noir Les Margiles, 2014.", "", 2014, "2014"),
    ("s2", "3 Flaschen.   NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
           "  Pinot Noir Les Margiles, 2015. glv.", "", 2015, "2015"),
]


def build_fixture():
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    pid = conn.execute(
        "INSERT INTO providers(name) VALUES ('fx')").lastrowid
    aid = conn.execute(
        "INSERT INTO auctions(provider_id, auction_id, title, auction_date)"
        " VALUES (?,?,?,?)", (pid, "a1", "a1", "2023-01-01")).lastrowid

    def insert(lot_no, raw_wine, producer, vintage=None, raw_vintage=None):
        conn.execute(
            "INSERT INTO lots(auction_id, lot_no, raw_wine, wine, producer,"
            " vintage, raw_vintage) VALUES (?,?,?,?,?,?,?)",
            (aid, lot_no, raw_wine, raw_wine, producer or None, vintage,
             raw_vintage))

    for lot_no, raw_wine, producer, vintage, raw_vintage in MARGILES_VARIANTS:
        insert(lot_no, raw_wine, producer, vintage, raw_vintage)
    for lot_no, raw_wine, producer in OTHER_CUVEES:
        insert(lot_no, raw_wine, producer)
    for lot_no, raw_wine, producer in MIXED_LOTS:
        insert(lot_no, raw_wine, producer)
    insert(*RUEDIN)
    for lot_no, raw_wine, producer, vintage, raw_vintage in SENTENCE_CLUSTER:
        insert(lot_no, raw_wine, producer, vintage, raw_vintage)
    for lot_no, raw_wine, producer in STEINFELS_MARGILES_VARIANTS:
        insert(lot_no, raw_wine, producer)
    insert(*SF_COMBINED)
    insert(*SF_CONDITION_AND_ESTIMATE)

    conn.commit()
    resolve_wines(conn)
    return conn


def wine_ref(conn, lot_no):
    return conn.execute(
        "SELECT wine_ref_id FROM lots WHERE lot_no=?", (lot_no,)).fetchone()[0]


class TestRochetteFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = build_fixture()

    def test_all_margiles_variants_collapse_to_one_wine(self):
        refs = {wine_ref(self.conn, lot_no)
                for lot_no, *_ in MARGILES_VARIANTS}
        self.assertNotIn(None, refs,
                         "every Margiles variant must resolve to a wine")
        self.assertEqual(len(refs), 1,
                         f"expected one wine, got wine_ref_ids {refs}")

    def test_collapsed_wine_is_pinot_noir_les_margiles(self):
        wid = wine_ref(self.conn, "m1")
        name = self.conn.execute(
            "SELECT canonical_name FROM wines WHERE id=?", (wid,)).fetchone()[0]
        self.assertEqual(name, "Pinot Noir Les Margiles")

    def test_other_cuvees_stay_distinct_from_margiles_and_each_other(self):
        margiles_id = wine_ref(self.conn, "m1")
        other_ids = {lot_no: wine_ref(self.conn, lot_no)
                     for lot_no, *_ in OTHER_CUVEES}
        self.assertNotIn(None, other_ids.values(),
                         "every real cuvee must still resolve to a wine")
        for lot_no, wid in other_ids.items():
            self.assertNotEqual(
                wid, margiles_id,
                f"{lot_no} must not be swept into Pinot Noir Les Margiles")
        self.assertEqual(
            len(set(other_ids.values())), len(other_ids),
            "the five distinct cuvees must not collapse into each other")

    def test_vintage_enumeration_mixed_lot_excluded(self):
        self.assertIsNone(wine_ref(self.conn, "x1"))
        kind = self.conn.execute(
            "SELECT lot_kind FROM lots WHERE lot_no='x1'").fetchone()[0]
        self.assertEqual(kind, "MIXED")

    def test_cuvee_enumeration_mixed_lot_excluded(self):
        self.assertIsNone(wine_ref(self.conn, "x2"))
        kind = self.conn.execute(
            "SELECT lot_kind FROM lots WHERE lot_no='x2'").fetchone()[0]
        self.assertEqual(kind, "MIXED")

    def test_ruedin_not_swept_into_rochette(self):
        wid = wine_ref(self.conn, "r1")
        self.assertIsNotNone(wid)
        producer = self.conn.execute(
            "SELECT producer FROM wines WHERE id=?", (wid,)).fetchone()[0]
        self.assertEqual(producer, "Domaine Ruedin")
        self.assertNotEqual(wid, wine_ref(self.conn, "m1"))

    def test_sentence_cluster_collapses_within_itself(self):
        # Known, deliberate limitation (see SENTENCE_CLUSTER's comment):
        # these collapse into ONE wine together, but not with the
        # wermuth-sa-style MARGILES_VARIANTS cluster above, since the
        # producer stays unresolved (blank) here.
        refs = {wine_ref(self.conn, lot_no) for lot_no, *_ in SENTENCE_CLUSTER}
        self.assertNotIn(None, refs)
        self.assertEqual(len(refs), 1)
        self.assertNotEqual(refs, {wine_ref(self.conn, "m1")})

    def test_steinfels_packaging_and_price_noise_variants_collapse(self):
        # The actual bug this fixture was extended for: steinfels' own
        # "OC."/"in 6er OC."/embedded "Schätzpreis: ... CHF" noise must
        # no longer fragment this wine into four separate rows (confirmed
        # real on the live archive: 63+1+1+1 = 66 lots before this fix).
        refs = {wine_ref(self.conn, lot_no)
                for lot_no, *_ in STEINFELS_MARGILES_VARIANTS}
        self.assertNotIn(None, refs,
                         "every steinfels variant must resolve to a wine")
        self.assertEqual(len(refs), 1,
                         f"expected one wine, got wine_ref_ids {refs}")

    def test_steinfels_cluster_name_is_noise_free(self):
        wid = wine_ref(self.conn, "sf1")
        name = self.conn.execute(
            "SELECT canonical_name FROM wines WHERE id=?", (wid,)).fetchone()[0]
        self.assertEqual(
            name, "NEUCHÂTEL Dom. de la Rochette, Jacques Tatasciore,"
                  " Pinot Noir Les Margiles")

    def test_steinfels_cluster_estimate_high_backfilled_from_text(self):
        # sf3's embedded "Schätzpreis: 900 - 1'800 CHF" is the only place
        # the upper bound exists (no structured estimate_high column was
        # ever given here) -- it must be backfilled, not just discarded.
        row = self.conn.execute(
            "SELECT estimate_low, estimate_high FROM lots"
            " WHERE lot_no='sf3'").fetchone()
        self.assertEqual(row, (900, 1800))

    def test_steinfels_cluster_is_ohk_flagged(self):
        # sf1/sf4 carry an OC-case marker; sf2 (the bare copy) does not.
        rows = dict(self.conn.execute(
            "SELECT lot_no, is_ohk FROM lots WHERE lot_no IN"
            " ('sf1','sf2','sf4')"))
        self.assertEqual(rows["sf1"], 1)
        self.assertEqual(rows["sf4"], 1)
        self.assertIsNone(rows["sf2"])

    def test_combined_oc_and_estimate_both_caught(self):
        # sf5: an OC marker and an embedded estimate in the SAME raw
        # string -- both noise shapes run at different pipeline points
        # (see SF_COMBINED's comment) but must both still be caught.
        self.assertEqual(wine_ref(self.conn, "sf5"), wine_ref(self.conn, "sf1"))
        row = self.conn.execute(
            "SELECT is_ohk, estimate_low, estimate_high FROM lots"
            " WHERE lot_no='sf5'").fetchone()
        self.assertEqual(row, (1, 720, 960))

    def test_condition_note_does_not_swallow_trailing_estimate(self):
        # sf6: a real condition remark ("in, glv") immediately followed
        # by an embedded estimate in the SAME raw string -- the estimate
        # must be extracted BEFORE condition.py's own right-to-left regex
        # would otherwise swallow it into condition_text along with the
        # real condition note (see SF_CONDITION_AND_ESTIMATE's comment).
        row = self.conn.execute(
            "SELECT condition_text, estimate_low, estimate_high FROM lots"
            " WHERE lot_no='sf6'").fetchone()
        self.assertEqual(row, ("glv", 1300, 1800))

    def test_steinfels_cluster_not_yet_merged_with_producer_field_cluster(self):
        # Documented, deliberate limitation (same as
        # test_sentence_cluster_collapses_within_itself above): merging
        # this sentence-style, blank-producer cluster with the
        # wermuth-sa/weinboerse/winebarrel producer-field cluster would
        # need free-text producer extraction, which this fix does not
        # attempt. A real follow-up, not a regression of this fix.
        self.assertNotEqual(wine_ref(self.conn, "sf1"), wine_ref(self.conn, "m1"))


if __name__ == "__main__":
    unittest.main()
