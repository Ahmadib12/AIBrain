from backend.app.agli.schemas import (
    CapabilityProfile,
    DialectMetadata,
    LanguageCapability,
    LanguageEntry,
    ScriptMetadata,
)


_REGISTERED = CapabilityProfile()


def _all_registered() -> dict[LanguageCapability, CapabilityProfile]:
    return {capability: _REGISTERED for capability in LanguageCapability}


class LanguageRegistry:
    def __init__(self, entries: tuple[LanguageEntry, ...]) -> None:
        self._entries = {entry.code: entry for entry in entries}

    def list_languages(self) -> tuple[LanguageEntry, ...]:
        return tuple(sorted(self._entries.values(), key=lambda entry: entry.code))

    def get(self, code: str) -> LanguageEntry | None:
        return self._entries.get(code.lower())

    def validate_entry(self, entry: LanguageEntry) -> LanguageEntry:
        if not entry.capabilities:
            raise ValueError("A language must have an explicit capability profile")
        return entry


language_registry = LanguageRegistry(
    (
        LanguageEntry(
            code="en",
            name="English",
            native_name="English",
            script=ScriptMetadata(code="Latn", name="Latin", direction="ltr"),
            dialects=(
                DialectMetadata(code="en-US", name="American English"),
                DialectMetadata(code="en-GB", name="British English"),
            ),
            capabilities=_all_registered(),
        ),
        LanguageEntry(
            code="es",
            name="Spanish",
            native_name="Español",
            script=ScriptMetadata(code="Latn", name="Latin", direction="ltr"),
            dialects=(
                DialectMetadata(code="es-ES", name="Castilian Spanish"),
                DialectMetadata(code="es-MX", name="Mexican Spanish"),
            ),
            capabilities=_all_registered(),
        ),
        LanguageEntry(
            code="fr",
            name="French",
            native_name="Français",
            script=ScriptMetadata(code="Latn", name="Latin", direction="ltr"),
            dialects=(DialectMetadata(code="fr-FR", name="French (France)"),),
            capabilities=_all_registered(),
        ),
        LanguageEntry(
            code="ar",
            name="Arabic",
            native_name="العربية",
            script=ScriptMetadata(code="Arab", name="Arabic", direction="rtl"),
            dialects=(
                DialectMetadata(code="ar-SA", name="Saudi Arabic"),
                DialectMetadata(code="ar-EG", name="Egyptian Arabic"),
            ),
            capabilities=_all_registered(),
        ),

        LanguageEntry(
            code="ha",
            name="Hausa",
            native_name="Hausa",
            script=ScriptMetadata(code="Latn", name="Latin (Boko)", direction="ltr"),
            dialects=(
                DialectMetadata(code="ha-NG", name="Nigerian Hausa"),
                DialectMetadata(code="ha-NE", name="Nigerien Hausa"),
            ),
            capabilities=_all_registered(),
        ),
        LanguageEntry(
            code="kr",
            name="Kanuri",
            native_name="Kanuri",
            script=ScriptMetadata(code="Latn", name="Latin", direction="ltr"),
            dialects=(DialectMetadata(code="kr-NG", name="Nigerian Kanuri"),),
            capabilities=_all_registered(),
        ),
        LanguageEntry(
            code="zh",
            name="Chinese",
            native_name="中文",
            script=ScriptMetadata(code="Hans", name="Simplified Chinese", direction="ltr"),
            dialects=(
                DialectMetadata(code="zh-CN", name="Mainland Mandarin"),
                DialectMetadata(code="zh-TW", name="Taiwan Mandarin"),
            ),
            capabilities=_all_registered(),
        ),
        LanguageEntry(
            code="yo",
            name="Yoruba",
            native_name="Yorùbá",
            script=ScriptMetadata(code="Latn", name="Latin", direction="ltr"),
            dialects=(DialectMetadata(code="yo-NG", name="Nigerian Yoruba"),),
            capabilities=_all_registered(),
        ),
        LanguageEntry(
            code="sw",
            name="Swahili",
            native_name="Kiswahili",
            script=ScriptMetadata(code="Latn", name="Latin", direction="ltr"),
            dialects=(
                DialectMetadata(code="sw-KE", name="Kenyan Swahili"),
                DialectMetadata(code="sw-TZ", name="Tanzanian Swahili"),
            ),
            capabilities=_all_registered(),
        ),
        LanguageEntry(
            code="hi",
            name="Hindi",
            native_name="हिन्दी",
            script=ScriptMetadata(code="Deva", name="Devanagari", direction="ltr"),
            dialects=(DialectMetadata(code="hi-IN", name="Indian Hindi"),),
            capabilities=_all_registered(),
        ),
        LanguageEntry(
            code="pt",
            name="Portuguese",
            native_name="Português",
            script=ScriptMetadata(code="Latn", name="Latin", direction="ltr"),
            dialects=(
                DialectMetadata(code="pt-BR", name="Brazilian Portuguese"),
                DialectMetadata(code="pt-PT", name="European Portuguese"),
            ),
            capabilities=_all_registered(),
        ),
        LanguageEntry(
            code="de",
            name="German",
            native_name="Deutsch",
            script=ScriptMetadata(code="Latn", name="Latin", direction="ltr"),
            dialects=(DialectMetadata(code="de-DE", name="Standard German"),),
            capabilities=_all_registered(),
        ),
        LanguageEntry(
            code="ru",
            name="Russian",
            native_name="Русский",
            script=ScriptMetadata(code="Cyrl", name="Cyrillic", direction="ltr"),
            dialects=(DialectMetadata(code="ru-RU", name="Russian"),),
            capabilities=_all_registered(),
        ),
    )
)
