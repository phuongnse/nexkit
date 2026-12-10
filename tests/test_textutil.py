import random
import unittest

from nexkit.textutil import SPLIT_END, SPLIT_START, join_text, split_text


def notes(count, code=()):
    """A numbered list inside collapsed notes, as a plan has, with a code block in the
    items numbered `code`."""
    lines = ["<details><summary>Implementation notes</summary>", ""]
    for number in range(1, count + 1):
        marker = f"{number}. "
        lines.append(f"{marker}Do step {number}.")
        if number in code:
            pad = " " * len(marker)
            lines += [f"{pad}```sh", f"{pad}echo {number}", f"{pad}```"]
    return "\n".join([*lines, "", "</details>", "", "---"])


class SplitTextTests(unittest.TestCase):
    def check(self, text, room, first=None):
        chunks = split_text(text, room, first)
        for number, chunk in enumerate(chunks):
            self.assertLessEqual(len(chunk), first if first and not number else room)
        self.assertEqual(join_text(chunks), text)
        return chunks

    def test_a_text_that_fits_is_one_chunk_as_it_is(self):
        self.assertEqual(split_text("a\nb\n", 10), ["a\nb\n"])
        self.assertEqual(split_text("", 10), [""])
        self.assertEqual(split_text("x" * 10, 100, 10), ["x" * 10])

    def test_every_chunk_is_within_its_room_and_joining_restores_the_text(self):
        text = "\n".join(f"line {n} " + "w" * (n % 17) for n in range(300))
        for room in (200, 333, 1000):
            self.assertGreater(len(self.check(text, room)), 1)
        # The first chunk has a room of its own.
        chunks = self.check(text, 400, first=900)
        self.assertGreater(len(chunks[0]), 400)
        chunks = self.check(text, 900, first=300)
        self.assertLessEqual(len(chunks[0]), 300)
        self.assertEqual(self.check("a\n\n\nb\n\n", 120, 120), ["a\n\n\nb\n\n"])

    def test_a_chunk_breaks_at_a_line_end(self):
        text = "\n".join(f"line {n}" for n in range(100))
        chunks = split_text(text, 120)
        self.assertEqual(join_text(chunks), text)
        for chunk in chunks[:-1]:
            self.assertEqual(SPLIT_END.fullmatch(chunk.split("\n")[-1]).group(2), "0")

    def test_a_line_longer_than_a_chunk_breaks_inside_the_line(self):
        text = "before\n" + "x" * 1000 + "\nafter"
        chunks = self.check(text, 300)
        self.assertGreaterEqual(len(chunks), 4)
        inside = [SPLIT_END.fullmatch(c.split("\n")[-1]).group(2) for c in chunks[:-1]]
        self.assertIn("1", inside)
        self.assertEqual(join_text(chunks).count("x"), 1000)

    def test_a_break_inside_the_details_closes_it_and_the_next_chunk_opens_it_again(self):
        text = notes(60)
        chunks = self.check(text, 400)
        self.assertGreater(len(chunks), 2)
        for number, chunk in enumerate(chunks):
            if number < len(chunks) - 1:
                self.assertIn("\n</details>\n<!-- nexkit:split-end 1 0 -->", chunk)
            if number:
                self.assertTrue(chunk.startswith("<!-- nexkit:split-start 2 -->\n<details>"))
                self.assertIn("</summary>\n\n", chunk)
        # Every chunk but the last that opens <details> closes it, as the last does.
        for chunk in chunks:
            self.assertEqual(chunk.count("<details>"), chunk.count("</details>"))

    def test_a_break_inside_a_code_block_closes_it_and_the_next_chunk_opens_it_again(self):
        code = [f"   code line {n}" for n in range(60)]
        lines = ["<details><summary>Notes</summary>", "", "1. Run:", "   ```sh", *code]
        text = "\n".join([*lines, "   ```", "2. Done.", "", "</details>"])
        chunks = self.check(text, 450)
        self.assertGreater(len(chunks), 2)
        for number, chunk in enumerate(chunks[:-1]):
            # The code block and the notes close at the end, innermost first.
            self.assertTrue(
                chunk.endswith("\n   ```\n</details>\n<!-- nexkit:split-end 2 0 -->"), chunk
            )
            if number:
                self.assertTrue(
                    chunk.startswith(
                        "<!-- nexkit:split-start 3 -->\n<details><summary>Notes</summary>\n\n"
                        "   ```sh\n"
                    ),
                    chunk,
                )
        # The last chunk closes what it opened again, with the text's own lines.
        self.assertTrue(chunks[-1].endswith("   ```\n2. Done.\n\n</details>"))
        for chunk in chunks:
            self.assertEqual(chunk.count("```") % 2, 0)

    def test_a_tilde_fence_and_a_longer_fence_close_only_with_their_own(self):
        body = "\n".join(["```` md", "```", "still code", "```", "more", *["code"] * 80, "````"])
        chunks = self.check(body, 300)
        self.assertGreater(len(chunks), 1)
        self.assertIn("\n````\n<!-- nexkit:split-end 1", chunks[0])
        text = "\n".join(["~~~", *["code"] * 80, "~~~", "after"])
        chunks = self.check(text, 200)
        self.assertIn("\n~~~\n<!-- nexkit:split-end 1", chunks[0])

    def test_a_details_line_inside_a_code_block_opens_nothing(self):
        text = "\n".join(["```", "<details>", *["code"] * 80, "```"])
        chunks = self.check(text, 200)
        self.assertNotIn("</details>", "".join(chunks))

    def test_only_the_markers_of_the_split_are_removed(self):
        quoted = "<!-- nexkit:split-start 1 -->\nq\n<!-- nexkit:split-end 0 0 -->"
        text = "\n".join([quoted] * 20)
        self.assertEqual(join_text(split_text(text, 200)), text)
        self.assertIsNone(SPLIT_START.fullmatch("x"))

    def test_the_room_must_hold_what_a_chunk_adds(self):
        with self.assertRaises(ValueError):
            split_text("x" * 500, 40)

    def test_random_texts_split_and_join_back(self):
        rng = random.Random(7)
        atoms = [
            "plain",
            "",
            "<details><summary>Notes</summary>",
            "</details>",
            "   ```sh",
            "   ```",
            "```",
            "~~~~",
            "long " * 30,
            "12. item",
        ]
        for _ in range(500):
            text = "\n".join(rng.choice(atoms) for _ in range(rng.randint(0, 50)))
            room = rng.randint(300, 600)
            first = rng.choice([None, rng.randint(300, 600)])
            self.check(text, room, first)


if __name__ == "__main__":
    unittest.main()
