from string import Formatter

from arcreel_market_core.message_keys import DEFINITION_MESSAGE_KEYS
from lib.i18n import MESSAGES, SUPPORTED_LOCALES


def test_definition_messages_have_matching_placeholders_in_all_locales():
    formatter = Formatter()
    for key in sorted(DEFINITION_MESSAGE_KEYS):
        fields = {}
        for locale in SUPPORTED_LOCALES:
            message = MESSAGES[locale].get(key)
            assert message, f"{locale} 缺少端点校验文案 {key}"
            fields[locale] = {name for _, name, _, _ in formatter.parse(message) if name is not None}
        assert all(names == fields["zh"] for names in fields.values()), (key, fields)
