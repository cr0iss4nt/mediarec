import type { Lang, StatusEvent } from "./types";

type Params = Record<string, unknown> | undefined;

const MEDIA: Record<Lang, Record<string, string>> = {
  en: {
    book: "books",
    screen: "movies and TV",
    anime: "anime",
    manga: "manga",
    music: "music",
    game: "games",
  },
  ru: {
    book: "книги",
    screen: "фильмы и сериалы",
    anime: "аниме",
    manga: "манга",
    music: "музыка",
    game: "игры",
  },
};

const SOURCES: Record<string, string> = {
  openlibrary: "Open Library",
  wikidata: "Wikidata",
  jikan: "Jikan (MyAnimeList)",
  igdb: "IGDB",
  musicbrainz: "MusicBrainz",
};

export const mediumName = (lang: Lang, medium: string) => MEDIA[lang][medium] ?? medium;
const sourceName = (s: unknown) => SOURCES[String(s)] ?? String(s);
const sourceList = (lang: Lang, v: unknown) =>
  (Array.isArray(v) ? v : [])
    .map(sourceName)
    .join(lang === "ru" ? " и " : " or ");

type Formatter = (lang: Lang, p: Params) => string;

const STATUS: Record<string, Record<Lang, Formatter>> = {
  "parsing.extracting": {
    en: () => "Reading your message",
    ru: () => "Читаю сообщение",
  },
  "parsing.escalated": {
    en: () => "Local model failed, retrying with a larger model",
    ru: () => "Локальная модель не справилась, пробую большую модель",
  },
  "resolving.titles": {
    en: () => "Matching titles with the catalog",
    ru: () => "Сопоставляю названия с каталогом",
  },
  "lookup.searching": {
    en: (_, p) => `Searching ${sourceName(p?.source)} for "${p?.title}"`,
    ru: (_, p) => `Ищу «${p?.title}» в ${sourceName(p?.source)}`,
  },
  "lookup.found": {
    en: (_, p) => `Found "${p?.title}" in ${sourceName(p?.source)}`,
    ru: (_, p) => `Нашёл «${p?.title}» в ${sourceName(p?.source)}`,
  },
  "lookup.not_found": {
    en: (l, p) => `Could not find "${p?.title}" in ${sourceList(l, p?.sources)}`,
    ru: (l, p) => `Не удалось найти «${p?.title}» в ${sourceList(l, p?.sources)}`,
  },
  "retrieving.medium": {
    en: (l, p) => `Looking for ${mediumName(l, String(p?.medium))}`,
    ru: (l, p) => `Ищу: ${mediumName(l, String(p?.medium))}`,
  },
  "ranking.diversified": {
    en: () => "Picking varied candidates",
    ru: () => "Отбираю разнообразные варианты",
  },
  "ranking.llm_fallback": {
    en: (_, p) => p?.reason === "invalid_output"
      ? "Model returned an unusable response; using the basic ranking"
      : "Model unavailable, using the basic ranking",
    ru: (_, p) => p?.reason === "invalid_output"
      ? "Модель вернула ответ, который не удалось использовать; использую базовое ранжирование"
      : "Модель недоступна, использую базовое ранжирование",
  },
  "writing.explaining": {
    en: () => "Writing explanations",
    ru: () => "Пишу объяснения",
  },
};

export const STATUS_CODES = Object.keys(STATUS);

export function statusText(lang: Lang, ev: StatusEvent): string {
  const f = STATUS[ev.code]?.[lang];
  return f ? f(lang, ev.params) : ev.code;
}

const ERRORS: Record<string, Record<Lang, string>> = {
  no_items: {
    en: "I could not find any works in your message. Name something you read, watched, played or listened to.",
    ru: "Я не нашёл в сообщении ни одного произведения. Назовите, что вы читали, смотрели, играли или слушали.",
  },
  extraction_failed: {
    en: "I could not understand the request. Please try again.",
    ru: "Не удалось разобрать запрос. Попробуйте ещё раз.",
  },
  internal_error: {
    en: "Something went wrong. Please try again.",
    ru: "Что-то пошло не так. Попробуйте ещё раз.",
  },
  rate_limited: {
    en: "Too many requests. Please wait a minute.",
    ru: "Слишком много запросов. Подождите минуту.",
  },
  network: {
    en: "Could not reach the server.",
    ru: "Не удалось связаться с сервером.",
  },
};

export const ERROR_CODES = Object.keys(ERRORS);
export const errorText = (lang: Lang, code: string) =>
  (ERRORS[code] ?? ERRORS.internal_error)[lang];

const UI = {
  en: {
    title: "Cross-medium recommender",
    placeholder: "e.g. I read Flowers for Algernon, recommend movies",
    send: "Send",
    stop: "Stop",
    steps: "Steps",
    notFound: "Not found",
    ambiguous: "Which one do you mean?",
    attributions: "Data sources",
    lookedUp: "Looked up live",
    reasonNotInCatalog: "not in the catalog",
    reasonNotIndexed: "not indexed yet",
    reasonLookupLimit: "lookup limit reached",
    reasonAmbiguous: "ambiguous",
    empty: "No recommendations found.",
  },
  ru: {
    title: "Рекомендации между видами искусства",
    placeholder: "например: я прочитал «Цветы для Элджернона», посоветуй фильмы",
    send: "Отправить",
    stop: "Стоп",
    steps: "Шаги",
    notFound: "Не найдено",
    ambiguous: "Что вы имеете в виду?",
    attributions: "Источники данных",
    lookedUp: "Найдено онлайн",
    reasonNotInCatalog: "нет в каталоге",
    reasonNotIndexed: "ещё не проиндексировано",
    reasonLookupLimit: "достигнут лимит поиска",
    reasonAmbiguous: "неоднозначно",
    empty: "Рекомендаций не найдено.",
  },
} as const;

export type UiKey = keyof (typeof UI)["en"];
export const ui = (lang: Lang, key: UiKey): string => UI[lang][key];

export const unresolvedReason = (lang: Lang, reason: string): string => {
  const map: Record<string, UiKey> = {
    not_in_catalog: "reasonNotInCatalog",
    not_indexed: "reasonNotIndexed",
    lookup_limit: "reasonLookupLimit",
    ambiguous: "reasonAmbiguous",
  };
  return map[reason] ? ui(lang, map[reason]) : reason;
};

export const defaultLang = (): Lang =>
  typeof navigator !== "undefined" && navigator.language.toLowerCase().startsWith("ru")
    ? "ru"
    : "en";
