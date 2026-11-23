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
  "resolving.preferences": {
    en: () => "Applying your preferences",
    ru: () => "Применяю ваши предпочтения",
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
    en: "I could not identify a work or recommendation preferences in your message. Name a work you liked, or ask for something by genre, trope or mood.",
    ru: "Не удалось распознать в сообщении произведение или пожелания для рекомендации. Назовите произведение, которое вам понравилось, или укажите жанр, сюжетный троп или настроение.",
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
    newChat: "New chat",
    history: "History",
    noHistory: "Your chats will appear here.",
    deleteChat: "Delete chat",
    clearHistory: "Clear history",
    clearConfirm: "Delete all chats? This cannot be undone.",
    language: "Language",
    theme: "Theme",
    themeSystem: "Auto",
    themeLight: "Light",
    themeDark: "Dark",
    menu: "Menu",
    emptyTitle: "What did you enjoy lately?",
    emptyText:
      "Name books, films, series, anime, manga, games or music you liked, and I will suggest similar works in other media.",
    emptyTry: "Try one of these",
    retry: "Try again",
    stopped: "The request was stopped.",
  },
  ru: {
    title: "Рекомендации по художественным произведениям",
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
    newChat: "Новый чат",
    history: "История",
    noHistory: "Здесь появятся ваши чаты.",
    deleteChat: "Удалить чат",
    clearHistory: "Очистить историю",
    clearConfirm: "Удалить все чаты? Это нельзя отменить.",
    language: "Язык",
    theme: "Тема",
    themeSystem: "Авто",
    themeLight: "Светлая",
    themeDark: "Тёмная",
    menu: "Меню",
    emptyTitle: "Что вам понравилось в последнее время?",
    emptyText:
      "Назовите книги, фильмы, сериалы, аниме, мангу, игры или музыку, которые вам понравились, и я предложу похожее в других видах искусства.",
    emptyTry: "Попробуйте один из примеров",
    retry: "Повторить",
    stopped: "Запрос остановлен.",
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

export const EXAMPLES: Record<Lang, string[]> = {
  en: [
    "I read Flowers for Algernon, recommend movies",
    "I loved Cowboy Bebop, what games and music are similar?",
    "I liked Dark Souls but not Skyrim, recommend books and anime",
    "My favorite book is The Master and Margarita, recommend series",
  ],
  ru: [
    "Я прочитал «Цветы для Элджернона», посоветуй фильмы",
    "Мне понравился Cowboy Bebop, что похожее есть в играх и музыке?",
    "Мне понравился Dark Souls, а Skyrim нет, посоветуй книги и аниме",
    "Моя любимая книга — «Мастер и Маргарита», посоветуй сериалы",
  ],
};
