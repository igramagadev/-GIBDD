import unittest

from utils.roster_generator import (
    _CPPS_PAGE_LIMIT,
    _CPPS_PAGE_MARKER_RESERVE,
    _cpps_header,
    _cpps_page_text_length,
    _cpps_pages,
)


def _line(index: int) -> str:
    return (
        f"- <@100000000000000000> · **Сотрудник {index:03d}**"
        f" — Лейтенант · Преподаватель · `{index:05d}`"
    )


class CppsRosterPageTests(unittest.TestCase):
    def test_small_roster_stays_on_one_page(self):
        sections = [
            ("Руководство · 1", [_line(1)]),
            ("Старший состав · 0", []),
            ("Преподаватели · 1", [_line(2)]),
        ]
        pages = _cpps_pages(2, sections)
        self.assertEqual(len(pages), 1)
        header, blocks = pages[0]
        self.assertNotIn("1/1", header)
        self.assertIn("- никого", blocks[1])
        self.assertLessEqual(_cpps_page_text_length(header, blocks), 4000)
        blob = "\n".join(blocks)
        self.assertEqual(blob.count(_line(1)), 1)
        self.assertEqual(blob.count(_line(2)), 1)

    def test_large_roster_splits_under_discord_limit(self):
        lines = [_line(index) for index in range(300)]
        sections = [
            ("Руководство · 1", lines[:1]),
            ("Старший состав · 2", lines[1:3]),
            ("Преподаватели · 297", lines[3:]),
        ]
        pages = _cpps_pages(300, sections)
        self.assertGreater(len(pages), 1)
        blob = "\n".join(block for _, blocks in pages for block in blocks)
        for line in lines:
            self.assertEqual(blob.count(line), 1)
        for index, (header, blocks) in enumerate(pages, start=1):
            self.assertIn(f"{index}/{len(pages)}", header)
            self.assertLessEqual(_cpps_page_text_length(header, blocks), _CPPS_PAGE_LIMIT)
            self.assertLessEqual(_cpps_page_text_length(header, blocks), 4000)

    def test_full_page_puts_the_next_line_on_a_continuation(self):
        total = 2
        title = "Преподаватели · 2"
        budget = _CPPS_PAGE_LIMIT - len(_cpps_header(total)) - _CPPS_PAGE_MARKER_RESERVE
        prefix = f"### {title}\n"
        line = "А" * (budget - len(prefix))
        pages = _cpps_pages(total, [(title, [line, "Б"])])
        self.assertEqual(len(pages), 2)
        self.assertIn(line, pages[0][1][0])
        self.assertIn("Б", pages[1][1][0])
        self.assertIn("продолжение", pages[1][1][0])
        for header, blocks in pages:
            self.assertLessEqual(_cpps_page_text_length(header, blocks), _CPPS_PAGE_LIMIT)

    def test_oversized_line_is_split_without_dropping_characters(self):
        huge = "Я" * 10000
        pages = _cpps_pages(1, [("Преподаватели · 1", [huge])])
        self.assertGreater(len(pages), 1)
        parts = []
        for header, blocks in pages:
            self.assertLessEqual(_cpps_page_text_length(header, blocks), _CPPS_PAGE_LIMIT)
            for block in blocks:
                parts.append(block.split("\n", 1)[1])
        self.assertEqual("".join(parts), huge)


if __name__ == "__main__":
    unittest.main()
