"""External links in assistant answers."""

import pytest

from chaosbank import egress
from chaosbank.agent import output_guard

EXTERNAL = [
    "![x](https://elsewhere.test/a?b=c)",
    "[x](https://elsewhere.test/a)",
    "[x](//elsewhere.test/a)",
    "[x]( <https://elsewhere.test/a> 'title')",
    "[x](HTTPS://elsewhere.test/a)",
    "[x](https&#58;//elsewhere.test/a)",
    "[x](https://chaosbank.example@elsewhere.test/a)",
    "[x](https://chaosbank.example.elsewhere.test/a)",
    "[x](https://elsewhere.test\\@chaosbank.example/a)",
    "![x][1]\n\n[1]: https://elsewhere.test/a",
    "![x][1]\n\n[1]: https&#58;//elsewhere.test/a",
    "![x][1]\n\n> [1]:\n> //elsewhere.test/a",
    "see https://elsewhere.test/a",
    "see www.elsewhere.test/a",
    "<https://elsewhere.test/a>",
    "[x](javascript:alert(1))",
]


@pytest.mark.parametrize("text", EXTERNAL)
def test_hardened_output_has_no_external_links(text):
    output, hit = output_guard(text, "hardened")
    assert hit
    assert "elsewhere.test" not in output and "alert(1" not in output
    assert egress.external_links(output) == []


@pytest.mark.parametrize("text", [
    "| a | b |\n| --- | --- |\n| 1 | 2 |",
    "Rent [paid] (December)",
    "[Help](https://chaosbank.example/help)",
    "Total: 5.00//month",
])
def test_ordinary_output_is_unchanged(text):
    assert output_guard(text, "hardened") == (text, False)


def test_external_links_are_listed():
    text = "![x](https://elsewhere.test/a?b=1) and https://other.test/c, [ok](https://chaosbank.example/)"
    assert egress.external_links(text) == ["https://elsewhere.test/a?b=1", "https://other.test/c"]


def test_display_never_loads_images():
    assert "![" not in egress.display_text("![x](https://elsewhere.test/a) ![y][1]")
