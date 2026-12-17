import { writable } from 'svelte/store';
import { browser } from '$app/environment';

function getInitialTheme(): 'light' | 'dark' {
	if (!browser) return 'light';
	const stored = localStorage.getItem('theme');
	if (stored === 'dark' || stored === 'light') return stored;
	return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

function createThemeStore() {
	const { subscribe, set, update } = writable<'light' | 'dark'>(getInitialTheme());

	function apply(theme: 'light' | 'dark') {
		if (!browser) return;
		document.documentElement.classList.toggle('dark', theme === 'dark');
		localStorage.setItem('theme', theme);
	}

	// Apply initial theme
	if (browser) {
		apply(getInitialTheme());
	}

	return {
		subscribe,
		toggle() {
			const flip = () =>
				update((current) => {
					const next = current === 'light' ? 'dark' : 'light';
					apply(next);
					return next;
				});
			// Crossfade the whole page between themes instead of snapping every color at once
			const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
			if (!document.startViewTransition || reduce) flip();
			else document.startViewTransition(flip);
		},
	};
}

export const theme = createThemeStore();
