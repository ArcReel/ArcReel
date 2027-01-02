from string import Formatter

from arcreel_market_core.message_keys import DEFINITION_MESSAGE_KEYS
from lib.i18n import DEFAULT_LOCALE, MESSAGES, SUPPORTED_LOCALES


def test_message_catalogs_cover_definition_keys_and_match_format_fields() -> None:
    formatter = Formatter()
    baseline = MESSAGES[DEFAULT_LOCALE]
    assert set(DEFINITION_MESSAGE_KEYS) <= baseline.keys()

    def fields(locale: str, key: str) -> set[tuple[str, str | None, str | None]]:
        message = MESSAGES[locale][key]
        assert message.strip(), (locale, key)
        try:
            return {
                (name, spec, conversion) for _, name, spec, conversion in formatter.parse(message) if name is not None
            }
        except ValueError as error:
            raise AssertionError((locale, key, message)) from error

    expected = {key: fields(DEFAULT_LOCALE, key) for key in baseline}
    for locale in set(SUPPORTED_LOCALES) - {DEFAULT_LOCALE}:
        assert MESSAGES[locale].keys() == baseline.keys(), locale
        for key, placeholders in expected.items():
            assert fields(locale, key) == placeholders, (locale, key)
