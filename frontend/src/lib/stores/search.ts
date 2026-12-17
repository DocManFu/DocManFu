import { writable } from 'svelte/store';
import { browser } from '$app/environment';

const RECENT_KEY = 'docmanfu:recent-searches';
const MAX_RECENT = 10;

function loadRecent(): string[] {
	if (!browser) return [];
	try {
		const raw = localStorage.getItem(RECENT_KEY);
		if (!raw) return [];
		const parsed = JSON.parse(raw);
		return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === 'string') : [];
	} catch {
		return [];
	}
}

function saveRecent(items: string[]) {
	if (!browser) return;
	try {
		localStorage.setItem(RECENT_KEY, JSON.stringify(items));
	} catch {
		// Ignore storage quota errors
	}
}

function createRecentSearchesStore() {
	const { subscribe, update, set } = writable<string[]>(loadRecent());

	return {
		subscribe,
		add(query: string) {
			const cleaned = query.trim();
			if (!cleaned) return;
			update((items) => {
				const next = [cleaned, ...items.filter((x) => x !== cleaned)].slice(0, MAX_RECENT);
				saveRecent(next);
				return next;
			});
		},
		remove(query: string) {
			update((items) => {
				const next = items.filter((x) => x !== query);
				saveRecent(next);
				return next;
			});
		},
		clear() {
			saveRecent([]);
			set([]);
		},
	};
}

export const recentSearches = createRecentSearchesStore();

function createCommandPaletteStore() {
	const { subscribe, set, update } = writable(false);
	return {
		subscribe,
		open: () => set(true),
		close: () => set(false),
		toggle: () => update((v) => !v),
	};
}

export const commandPaletteOpen = createCommandPaletteStore();
