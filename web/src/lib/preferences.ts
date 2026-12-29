import {
  CircleCheck,
  CircleHelp,
  CircleMinus,
  CircleX,
  type LucideIcon,
  Star,
} from "lucide-react";

import type { PreferenceState } from "#/api/generated/model";

export interface Preference {
  value: PreferenceState;
  icon: LucideIcon;
  name: string;
  meaning: string;
  activeClass: string;
  /** Keeps the active color under the pointer. */
  hoverClass: string;
}

/** Every rating, from best to worst: the order in which the user sees them. */
export const PREFERENCES: readonly Preference[] = [
  {
    value: "star",
    icon: Star,
    name: "Star",
    meaning: "always welcome",
    activeClass: "text-rating-star bg-rating-star/15",
    hoverClass:
      "hover:text-rating-star hover:bg-rating-star/25 dark:hover:bg-rating-star/25",
  },
  {
    value: "yah",
    icon: CircleCheck,
    name: "Yah",
    meaning: "keep in rotation",
    activeClass: "text-rating-yah bg-rating-yah/15",
    hoverClass:
      "hover:text-rating-yah hover:bg-rating-yah/25 dark:hover:bg-rating-yah/25",
  },
  {
    value: "hmm",
    icon: CircleHelp,
    name: "Hmm",
    meaning: "need to listen",
    activeClass: "text-rating-hmm bg-rating-hmm/15",
    hoverClass:
      "hover:text-rating-hmm hover:bg-rating-hmm/25 dark:hover:bg-rating-hmm/25",
  },
  {
    value: "skip",
    icon: CircleMinus,
    name: "Skip",
    meaning: "fine, but I don't need this one",
    activeClass: "text-rating-skip bg-rating-skip/15",
    hoverClass:
      "hover:text-rating-skip hover:bg-rating-skip/25 dark:hover:bg-rating-skip/25",
  },
  {
    value: "nah",
    icon: CircleX,
    name: "Nah",
    meaning: "not for me",
    activeClass: "text-rating-nah bg-rating-nah/15",
    hoverClass:
      "hover:text-rating-nah hover:bg-rating-nah/25 dark:hover:bg-rating-nah/25",
  },
];

/** The rating that a string names, or null. */
export function parsePreference(raw: string | null): PreferenceState | null {
  return PREFERENCES.find(({ value }) => value === raw)?.value ?? null;
}

export function preferenceName(state: PreferenceState): string {
  return PREFERENCES.find(({ value }) => value === state)?.name ?? state;
}
