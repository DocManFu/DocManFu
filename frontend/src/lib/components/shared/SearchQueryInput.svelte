<script lang="ts">
	import { onDestroy, tick } from 'svelte';
	import { debounce } from '$lib/utils/debounce.js';
	import { formatDocumentType } from '$lib/utils/format.js';
	import {
		DOCUMENT_TYPES,
		OPERATORS,
		OPERATOR_ALIASES,
		quoteValue,
		tokenAt,
		tokenizeForHighlight,
	} from '$lib/utils/searchQuery.js';

	interface Props {
		value: string;
		/** Tag names offered after `tag:` */
		tags?: string[];
		/** Company names offered after `company:` */
		companies?: string[];
		placeholder?: string;
		showFilterButton?: boolean;
		filtersOpen?: boolean;
		onToggleFilters?: () => void;
		onSearch: (query: string) => void;
		autofocus?: boolean;
	}

	let {
		value = $bindable(),
		tags = [],
		companies = [],
		placeholder = 'Search documents…',
		showFilterButton = false,
		filtersOpen = false,
		onToggleFilters,
		onSearch,
		autofocus = false,
	}: Props = $props();

	interface Suggestion {
		label: string;
		hint: string;
		insert: string;
		/** Inserting an operator name keeps the menu open for its values */
		continues: boolean;
	}

	let input: HTMLInputElement;
	let mirror: HTMLDivElement;
	let suggestions = $state<Suggestion[]>([]);
	let active = $state(-1);
	let token = { start: 0, end: 0, text: '' };

	const segments = $derived(tokenizeForHighlight(value));

	// Skip if the query changed since (e.g. a facet click replaced it)
	const debouncedSearch = debounce((q: string) => {
		if (q === value) onSearch(q);
	}, 350);
	onDestroy(() => debouncedSearch.cancel());

	function syncScroll() {
		if (mirror && input) {
			mirror.scrollLeft = input.scrollLeft;
		}
	}

	function valuesFor(key: string): { value: string; hint: string }[] {
		if (key === 'tag') return tags.map((t) => ({ value: t, hint: 'tag' }));
		if (key === 'company') return companies.map((c) => ({ value: c, hint: 'company' }));
		if (key === 'type')
			return DOCUMENT_TYPES.map((t) => ({ value: t, hint: formatDocumentType(t) }));
		const op = OPERATORS.find((o) => o.key === key);
		return (op?.values ?? []).map((v) => ({ value: v, hint: op!.description }));
	}

	function computeSuggestions() {
		token = tokenAt(value, input?.selectionStart ?? value.length);
		const neg = token.text.startsWith('-') ? '-' : '';
		const body = token.text.slice(neg.length);
		const opMatch = body.match(/^([A-Za-z_]+):("?)([^"]*)"?$/);
		let next: Suggestion[] = [];

		if (opMatch) {
			const typed = opMatch[1].toLowerCase();
			const key = OPERATOR_ALIASES[typed] ?? typed;
			const isQuoted = opMatch[2] === '"';
			const rawVal = opMatch[3];
			const opMeta = OPERATORS.find((o) => o.key === key);

			// Support comma-separated OR autocomplete for unquoted multi-value operators
			let prefixVals = '';
			let partial = rawVal.toLowerCase();
			let existingSet = new Set<string>();
			if (!isQuoted && opMeta?.multi && rawVal.includes(',')) {
				const lastComma = rawVal.lastIndexOf(',');
				prefixVals = rawVal.slice(0, lastComma + 1);
				partial = rawVal.slice(lastComma + 1).toLowerCase();
				existingSet = new Set(
					rawVal
						.slice(0, lastComma)
						.split(',')
						.map((v) => v.trim().toLowerCase())
						.filter(Boolean),
				);
			}

			next = valuesFor(key)
				.filter((v) => {
					const low = v.value.toLowerCase();
					return low.includes(partial) && low !== partial && !existingSet.has(low);
				})
				.sort(
					(a, b) =>
						Number(!a.value.toLowerCase().startsWith(partial)) -
						Number(!b.value.toLowerCase().startsWith(partial)),
				)
				.slice(0, 8)
				.map((v) => {
					const combined = prefixVals
						? `${prefixVals}${v.value.replace(/\s+/g, '_')}`
						: quoteValue(v.value);
					return {
						label: `${neg}${typed}:${prefixVals}${v.value}`,
						hint: v.hint,
						insert: `${neg}${typed}:${combined} `,
						continues: false,
					};
				});
		} else if (/^[A-Za-z_]+$/.test(body)) {
			const typed = body.toLowerCase();
			next = OPERATORS.filter((o) => o.key.startsWith(typed)).map((o) => ({
				label: `${neg}${o.key}:`,
				hint: `${o.description} — e.g. ${o.example}`,
				insert: `${neg}${o.key}:`,
				continues: true,
			}));
		}

		suggestions = next;
		active = -1;
	}

	async function accept(s: Suggestion) {
		const caret = token.start + s.insert.length;
		const rest = value.slice(token.end);
		value = value.slice(0, token.start) + s.insert + (s.continues ? rest : rest.trimStart());
		await tick();
		input.focus();
		input.setSelectionRange(caret, caret);
		syncScroll();
		if (s.continues) {
			computeSuggestions();
		} else {
			suggestions = [];
			debouncedSearch.cancel();
			onSearch(value);
		}
	}

	function handleInput(e: Event) {
		value = (e.target as HTMLInputElement).value;
		syncScroll();
		computeSuggestions();
		if (suggestions.length === 0) debouncedSearch(value);
		else debouncedSearch.cancel();
	}

	function handleKeydown(e: KeyboardEvent) {
		const open = suggestions.length > 0;
		if (e.key === 'ArrowDown' && open) {
			e.preventDefault();
			active = (active + 1) % suggestions.length;
		} else if (e.key === 'ArrowUp' && open) {
			e.preventDefault();
			active = active <= 0 ? suggestions.length - 1 : active - 1;
		} else if (e.key === 'Tab' && !e.shiftKey && open) {
			e.preventDefault();
			accept(suggestions[Math.max(active, 0)]);
		} else if (e.key === 'Enter') {
			e.preventDefault();
			if (open && active >= 0) {
				accept(suggestions[active]);
			} else {
				suggestions = [];
				debouncedSearch.cancel();
				onSearch(value);
			}
		} else if (e.key === 'Escape' && open) {
			e.preventDefault();
			e.stopPropagation();
			suggestions = [];
		}
	}

	function clear() {
		debouncedSearch.cancel();
		value = '';
		suggestions = [];
		onSearch('');
		input.focus();
	}

	export function focus() {
		input?.focus();
	}

	export function closeSuggestions() {
		suggestions = [];
	}

	function segmentClass(kind: string): string {
		switch (kind) {
			case 'op-key':
				return 'text-brand-600 dark:text-brand-400 font-semibold';
			case 'op-val':
				return 'text-brand-800 dark:text-brand-200';
			case 'neg-key':
				return 'text-red-600 dark:text-red-400 font-semibold';
			case 'neg-val':
				return 'text-red-700 dark:text-red-300';
			case 'phrase':
				return 'text-emerald-700 dark:text-emerald-300';
			case 'logic':
				return 'text-amber-600 dark:text-amber-400 font-semibold';
			default:
				return 'text-gray-900 dark:text-gray-100';
		}
	}
</script>

<div class="relative">
	<span
		class="i-lucide-search absolute left-3 top-1/2 -translate-y-1/2 text-gray-400 dark:text-gray-500 z-10 pointer-events-none"
	></span>

	<!-- Syntax-highlighting mirror behind the transparent-text input -->
	<div
		bind:this={mirror}
		aria-hidden="true"
		class="pointer-events-none absolute inset-0 flex items-center overflow-hidden whitespace-pre font-mono text-sm pl-10 {showFilterButton
			? 'pr-16'
			: 'pr-8'} py-2 border border-transparent select-none"
	>
		{#each segments as seg, idx (idx)}<span class={segmentClass(seg.kind)}>{seg.text}</span>{/each}
	</div>

	<input
		bind:this={input}
		type="text"
		class="input-base relative bg-transparent pl-10 {showFilterButton
			? 'pr-16'
			: 'pr-8'} font-mono text-sm text-transparent caret-gray-900 dark:caret-gray-100 selection:bg-brand-200/60 dark:selection:bg-brand-700/50"
		{placeholder}
		{value}
		{autofocus}
		role="combobox"
		aria-label="Search documents"
		aria-expanded={suggestions.length > 0}
		aria-controls="search-suggestions"
		aria-autocomplete="list"
		aria-activedescendant={suggestions.length > 0 && active >= 0
			? `search-suggestion-${active}`
			: undefined}
		autocomplete="off"
		spellcheck="false"
		oninput={handleInput}
		onkeydown={handleKeydown}
		onscroll={syncScroll}
		onclick={computeSuggestions}
		onkeyup={(e) => {
			syncScroll();
			if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) computeSuggestions();
		}}
		onblur={() => (suggestions = [])}
	/>

	<div class="absolute right-2 top-1/2 -translate-y-1/2 flex items-center gap-1 z-10">
		{#if value}
			<button
				type="button"
				class="p-1 text-gray-400 hover:text-gray-600 dark:hover:text-gray-300 cursor-pointer"
				aria-label="Clear search"
				onclick={clear}
			>
				<span class="i-lucide-x text-sm block"></span>
			</button>
		{/if}
		{#if showFilterButton && onToggleFilters}
			<button
				type="button"
				class="p-1 rounded cursor-pointer transition-colors {filtersOpen
					? 'text-brand-600 bg-brand-50 dark:text-brand-400 dark:bg-brand-900/30'
					: 'text-gray-400 hover:text-gray-600 dark:hover:text-gray-300'}"
				aria-label="Open visual filter builder"
				aria-expanded={filtersOpen}
				title="Filter builder"
				onclick={onToggleFilters}
			>
				<span class="i-lucide-sliders-horizontal text-sm block"></span>
			</button>
		{/if}
	</div>

	{#if suggestions.length > 0}
		<ul
			id="search-suggestions"
			role="listbox"
			class="absolute z-30 mt-1 w-full max-w-md card py-1 shadow-lg overflow-hidden"
		>
			{#each suggestions as s, i (s.label)}
				<li
					id="search-suggestion-{i}"
					role="option"
					aria-selected={i === active}
					class="flex items-baseline gap-3 px-3 py-1.5 text-sm cursor-pointer {i === active
						? 'bg-brand-50 dark:bg-brand-900/30'
						: 'hover:bg-gray-50 dark:hover:bg-gray-700/50'}"
					onmousedown={(e) => {
						e.preventDefault();
						accept(s);
					}}
				>
					<span class="font-mono text-gray-900 dark:text-gray-100">{s.label}</span>
					<span class="text-xs text-gray-500 dark:text-gray-400 truncate">{s.hint}</span>
				</li>
			{/each}
		</ul>
	{/if}
</div>
