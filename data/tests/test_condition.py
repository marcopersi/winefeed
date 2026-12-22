import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from wine_resolution.condition import strip_condition_notes  # noqa: E402


class TestStripConditionNotes(unittest.TestCase):
    def test_no_noise_unchanged(self):
        self.assertEqual(
            strip_condition_notes("Pinot Noir Les Margiles"),
            ("Pinot Noir Les Margiles", None))

    def test_foto_pointer_dropped_with_no_note(self):
        # A catalog-photo pointer carries no information, unlike a real
        # condition remark -- it is removed outright, not preserved.
        self.assertEqual(
            strip_condition_notes("Pinot Noir Les Margiles (FOTO: Katalog)"),
            ("Pinot Noir Les Margiles", None))

    def test_bare_foto_with_no_parens_dropped(self):
        # weinboerse: raw text is sometimes exactly this, no parens at all.
        self.assertEqual(
            strip_condition_notes("FOTO: Katalog"),
            ("", None))

    def test_trailing_foto_with_no_parens_dropped(self):
        self.assertEqual(
            strip_condition_notes("Against the Wall (Syrah) FOTO: Katalog"),
            ("Against the Wall (Syrah)", None))

    def test_unclosed_foto_paren_dropped(self):
        # weinboerse: raw text is truncated right after "(FOTO", no
        # closing paren ever appears in the source at all.
        self.assertEqual(
            strip_condition_notes("Bonnes Mares gr.c. (FOTO"),
            ("Bonnes Mares gr.c", None))

    def test_unclosed_foto_paren_with_colon_dropped(self):
        self.assertEqual(
            strip_condition_notes("Clos de Vougeot gr.c. (FOTO:"),
            ("Clos de Vougeot gr.c", None))

    def test_semicolon_separated_condition_note(self):
        cleaned, note = strip_condition_notes(
            "Gevrey-Chambertin 1er Les Corbeaux Vieilles Vignes;"
            " 1x Etikett gerissen")
        self.assertEqual(cleaned,
                         "Gevrey-Chambertin 1er Les Corbeaux Vieilles Vignes")
        self.assertEqual(note, "1x Etikett gerissen")

    def test_comma_separated_multi_clause_condition_note(self):
        cleaned, note = strip_condition_notes(
            "Cuvée Vieilles Vignes 4.7cm, Etikett befleckt und leicht"
            " geschürft, Kapsel verkrustet, Zeichen von Ausfluss")
        self.assertEqual(cleaned, "Cuvée Vieilles Vignes 4.7cm")
        self.assertEqual(
            note,
            "Etikett befleckt und leicht geschürft, Kapsel verkrustet,"
            " Zeichen von Ausfluss")

    def test_appended_with_no_separator(self):
        cleaned, note = strip_condition_notes(
            "Mazis-Chambertin Grand Cru Vieilles Vignes"
            " Signierte Jahrgangsetikette")
        self.assertEqual(cleaned, "Mazis-Chambertin Grand Cru Vieilles Vignes")
        self.assertEqual(note, "Signierte Jahrgangsetikette")

    def test_digit_glued_short_code(self):
        # "1glv"/"2glv" (steinfels/wermuth-sa's own condition shorthand) has
        # no word boundary between the leading digit and the letters.
        cleaned, note = strip_condition_notes(
            "Pinot Noir Les Margiles,  . 1glv, glz.")
        self.assertEqual(cleaned, "Pinot Noir Les Margiles")
        self.assertEqual(note, "1glv, glz")

    def test_existing_condition_text_is_not_overwritten_by_caller(self):
        # build_wines._clean_wine_text, not this function, decides whether
        # to keep an existing condition_text -- this function always
        # returns what it found so the caller can make that call.
        cleaned, note = strip_condition_notes("Roussanne Vieilles Vignes"
                                              " 1x Etikett geschürft")
        self.assertEqual(cleaned, "Roussanne Vieilles Vignes")
        self.assertEqual(note, "1x Etikett geschürft")

    def test_none_input(self):
        self.assertEqual(strip_condition_notes(None), (None, None))

    def test_leading_orphan_punctuation_is_tidied(self):
        # Vintage separation elsewhere can leave a leading separator
        # behind ("1 bottle. NEUCHÂTEL ..." -> ". NEUCHÂTEL ..."); this
        # function tidies it even when there is no condition note at all.
        cleaned, note = strip_condition_notes(". NEUCHÂTEL Pinot Noir")
        self.assertEqual(cleaned, "NEUCHÂTEL Pinot Noir")
        self.assertIsNone(note)


if __name__ == "__main__":
    unittest.main()
