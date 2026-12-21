// Feature switches. Topics/flashcards are off for now (roadmap step 12
// brings them back): the components and API helpers are all still here,
// they're just not reachable. Set VITE_TOPICS_ENABLED=true to turn on
// (the backend needs TOPICS_ENABLED=true too).
export const TOPICS_ENABLED = import.meta.env.VITE_TOPICS_ENABLED === "true";
