<script lang="ts">
	import { onDestroy, tick } from 'svelte';
	import { goto } from '$app/navigation';
	import { getSearchSuggestions, searchDocuments } from '$lib/api/documents.js';
	import { listSavedSearches } from '$lib/api/savedSearches.js';
	import { commandPaletteOpen, recentSearches } from '$lib/stores/search.js';
	import { documentsListUrl } from '$lib/stores/preferences.js';
	import { debounce } from '$lib/utils/debounce.js';
	import { lightDismiss } from '$lib/utils/dialogLightDismiss.js';
	import { formatDate, formatDocumentType } from '$lib/utils/format.js';
	import { highlightWords } from '$lib/utils/searchQuery.js';
	import type { SavedSearch, SearchResultItem, SearchTerm } from '$lib/types/index.js';

	let dialogEl: HTMLDialogElement;
	let inputEl: HTMLInputElement;

	let query = $state('');
	let results = $state<SearchResultItem[]>([]);
	let resultTerms = $state<SearchTerm[]>([]);
	let total = $state(0);
	let loading = $state(false);
	let selectedIdx = $state(0);
	let savedSearches = $state<SavedSearch[]>([]);
	let aiAvailable = $state(false);
	let requestId = 0;

	let recent = $state<string[]>([]);
	const unsubRecent = recentSearches.subscribe((v) => (recent = v));

	const debouncedFetch = debounce(async (q: string) => {
		const id = ++requestId;
		if (!q.trim()) {
			results = [];
			resultTerms = [];
			total = 0;
			loading = false;
			return;
		}
		loading = true;
		try {
			const res = await searchDocuments({ q, limit: 6 });
			if (id !== requestId) return;
			results = res.documents;
			resultTerms = res.terms;
			total = res.total;
			aiAvailable = res.ai_available;
			selectedIdx = 0;
		} catch {
			if (id !== requestId) return;
			results = [];
			total = 0;
		} finally {
			if (id === requestId) loading = false;
		}
	}, 200);

	async function loadMeta() {
		try {
			const [saved, suggestions] = await Promise.all([
				listSavedSearches().catch(() => []),
				getSearchSuggestions().catch(() => null),
			]);
			savedSearches = saved;
			if (suggestions) aiAvailable = suggestions.ai_available;
		} catch {
			// Non-fatal
		}
	}

	const unsubOpen = commandPaletteOpen.subscribe(async (isOpen) => {
		if (!dialogEl) return;
		if (isOpen && !dialogEl.open) {
			dialogEl.showModal();
			loadMeta();
			await tick();
			inputEl?.focus();
			inputEl?.select();
		} else if (!isOpen && dialogEl.open) {
			dialogEl.close();
		}
	});

	onDestroy(() => {
		unsubOpen();
		unsubRecent();
		debouncedFetch.cancel();
	});

	function handleClose() {
		dialogEl.returnValue = '';
		commandPaletteOpen.close();
	}

	function goToFullSearch(q: string, askMode = false) {
		const trimmed = q.trim();
		if (trimmed) recentSearches.add(trimmed);
		commandPaletteOpen.close();
		const params = new URLSearchParams();
		if (trimmed) params.set('q', trimmed);
		if (askMode) params.set('ask', '1');
		goto(`/search?${params.toString()}`);
	}

	function openDocument(doc: SearchResultItem) {
		const trimmed = query.trim();
		if (trimmed) {
			recentSearches.add(trimmed);
			documentsListUrl.set(`/search?q=${encodeURIComponent(trimmed)}`);
		}
		commandPaletteOpen.close();
		const hl = highlightWords(trimmed, resultTerms);
		goto(`/documents/${doc.id}${hl ? `?q=${encodeURIComponent(hl)}` : ''}`);
	}

	function handleInput(e: Event) {
		query = (e.target as HTMLInputElement).value;
		debouncedFetch(query);
	}

	function handleKeydown(e: KeyboardEvent) {
		if (e.key === 'ArrowDown') {
			e.preventDefault();
			const count = query.trim() ? results.length + 1 : savedSearches.length + recent.length;
			if (count > 0) selectedIdx = (selectedIdx + 1) % count;
		} else if (e.key === 'ArrowUp') {
			e.preventDefault();
			const count = query.trim() ? results.length + 1 : savedSearches.length + recent.length;
			if (count > 0) selectedIdx = selectedIdx <= 0 ? count - 1 : selectedIdx - 1;
		} else if (e.key === 'Enter') {
			e.preventDefault();
			if (e.shiftKey || !query.trim()) {
				if (query.trim()) {
					goToFullSearch(query);
				} else if (selectedIdx < savedSearches.length) {
					goToFullSearch(savedSearches[selectedIdx].query);
				} else {
					const rIdx = selectedIdx - savedSearches.length;
					if (recent[rIdx]) goToFullSearch(recent[rIdx]);
				}
				return;
			}
			if (results.length > 0 && selectedIdx < results.length) {
				openDocument(results[selectedIdx]);
			} else {
				goToFullSearch(query);
			}
		}
	}
</script>

<!-- Native modal dialog with light-dismiss; no role="dialog" or aria-modal needed -->
<dialog
	bind:this={dialogEl}
	use:lightDismiss
	{...{ closedby: 'any' } as Record<string, string>}
	aria-labelledby="cmd-palette-title"
	onclose={handleClose}
	class="cmd-dialog p-0 m-auto mt-[10vh] w-[min(640px,calc(100vw-2rem))] rounded-xl bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-700 shadow-2xl text-gray-900 dark:text-gray-100"
>
	<h1 id="cmd-palette-title" class="sr-only">Quick Search</h1>

	<div class="flex items-center gap-2 px-4 py-3 border-b border-gray-200 dark:border-gray-700">
		<span class="i-lucide-search text-gray-400 shrink-0"></span>
		<input
			bind:this={inputEl}
			type="text"
			class="flex-1 bg-transparent text-sm font-mono focus:outline-none text-gray-900 dark:text-gray-100 placeholder:text-gray-400"
			placeholder="Search docs, operators (tag:bill, amount:>100)…"
			value={query}
			autocomplete="off"
			spellcheck="false"
			oninput={handleInput}
			onkeydown={handleKeydown}
		/>
		{#if loading}
			<span class="i-lucide-loader-2 animate-spin text-gray-400 text-sm"></span>
		{:else if query}
			<button
				type="button"
				class="btn-icon !p-1"
				aria-label="Clear query"
				onclick={() => {
					query = '';
					results = [];
					total = 0;
					inputEl?.focus();
				}}
			>
				<span class="i-lucide-x text-xs"></span>
			</button>
		{/if}
		<button
			type="button"
			class="text-xs px-1.5 py-0.5 rounded border border-gray-200 dark:border-gray-700 text-gray-500 hover:text-gray-700 dark:hover:text-gray-300 cursor-pointer"
			aria-label="Close quick search"
			onclick={() => dialogEl.close()}
		>
			Esc
		</button>
	</div>

	<div class="max-h-[60vh] overflow-y-auto p-2 space-y-2">
		{#if query.trim()}
			{#if results.length > 0}
				<div>
					<div class="px-2 py-1 text-[11px] font-semibold uppercase tracking-wide text-gray-400">
						Documents ({total})
					</div>
					<ul class="space-y-0.5">
						{#each results as doc, i (doc.id)}
							<li>
								<button
									type="button"
									class="w-full flex items-center gap-3 px-3 py-2 rounded-lg text-left cursor-pointer transition-colors {selectedIdx ===
									i
										? 'bg-brand-50 dark:bg-brand-900/30'
										: 'hover:bg-gray-100 dark:hover:bg-gray-800'}"
									onclick={() => openDocument(doc)}
								>
									<span class="i-lucide-file-text text-brand-600 dark:text-brand-400 shrink-0"
									></span>
									<div class="flex-1 min-w-0">
										<div class="text-sm font-medium truncate">
											{doc.ai_generated_name || doc.original_name}
										</div>
										<div class="flex items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
											{#if doc.document_type}
												<span>{formatDocumentType(doc.document_type)}</span>
											{/if}
											{#if doc.company}
												<span>· {doc.company}</span>
											{/if}
											{#if doc.amount}
												<span class="font-medium text-gray-700 dark:text-gray-300"
													>· {doc.amount}</span
												>
											{/if}
											{#if doc.document_date}
												<span>· {formatDate(`${doc.document_date}T00:00:00`)}</span>
											{/if}
										</div>
									</div>
									<span class="i-lucide-corner-down-left text-xs text-gray-400 shrink-0"></span>
								</button>
							</li>
						{/each}
					</ul>
				</div>
			{:else if !loading}
				<p class="text-center text-sm text-gray-500 dark:text-gray-400 py-6">
					No instant matches for <code class="font-mono">{query}</code>
				</p>
			{/if}

			<div class="border-t border-gray-100 dark:border-gray-800 pt-2 flex flex-wrap gap-1.5">
				<button
					type="button"
					class="flex-1 flex items-center justify-between px-3 py-2 rounded-lg text-sm cursor-pointer {selectedIdx ===
					results.length
						? 'bg-brand-50 text-brand-700 dark:bg-brand-900/30 dark:text-brand-300'
						: 'hover:bg-gray-100 dark:hover:bg-gray-800'}"
					onclick={() => goToFullSearch(query)}
				>
					<span class="flex items-center gap-2">
						<span class="i-lucide-search text-xs"></span>
						Search all results for <strong class="font-mono">"{query.trim()}"</strong>
					</span>
					<span class="text-xs text-gray-400">Shift+↵</span>
				</button>
				{#if aiAvailable}
					<button
						type="button"
						class="flex items-center gap-1.5 px-3 py-2 rounded-lg text-sm text-brand-700 bg-brand-50 hover:bg-brand-100 dark:text-brand-300 dark:bg-brand-900/30 dark:hover:bg-brand-900/50 cursor-pointer"
						onclick={() => goToFullSearch(query, true)}
					>
						<span class="i-lucide-sparkles text-xs"></span>
						Ask AI
					</button>
				{/if}
			</div>
		{:else}
			{#if savedSearches.length > 0}
				<div>
					<div class="px-2 py-1 text-[11px] font-semibold uppercase tracking-wide text-gray-400">
						Saved Searches
					</div>
					<ul class="space-y-0.5">
						{#each savedSearches as saved, i (saved.id)}
							<li>
								<button
									type="button"
									class="w-full flex items-center justify-between gap-2 px-3 py-2 rounded-lg text-left text-sm cursor-pointer {selectedIdx ===
									i
										? 'bg-brand-50 dark:bg-brand-900/30'
										: 'hover:bg-gray-100 dark:hover:bg-gray-800'}"
									onclick={() => goToFullSearch(saved.query)}
								>
									<span class="flex items-center gap-2 min-w-0">
										<span
											class="{saved.pinned
												? 'i-lucide-pin text-brand-600 dark:text-brand-400'
												: 'i-lucide-bookmark text-gray-400'} shrink-0 text-xs"
										></span>
										<span class="font-medium truncate">{saved.name}</span>
									</span>
									<code class="text-xs text-gray-400 font-mono truncate max-w-[50%]"
										>{saved.query}</code
									>
								</button>
							</li>
						{/each}
					</ul>
				</div>
			{/if}

			{#if recent.length > 0}
				<div>
					<div
						class="px-2 py-1 flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-gray-400"
					>
						<span>Recent Searches</span>
						<button
							type="button"
							class="normal-case font-normal hover:text-gray-600 dark:hover:text-gray-200 cursor-pointer"
							onclick={() => recentSearches.clear()}
						>
							Clear
						</button>
					</div>
					<ul class="space-y-0.5">
						{#each recent.slice(0, 5) as item, i (item)}
							{@const idx = savedSearches.length + i}
							<li>
								<button
									type="button"
									class="w-full flex items-center gap-2 px-3 py-1.5 rounded-lg text-left text-sm font-mono cursor-pointer {selectedIdx ===
									idx
										? 'bg-brand-50 dark:bg-brand-900/30'
										: 'hover:bg-gray-100 dark:hover:bg-gray-800'}"
									onclick={() => goToFullSearch(item)}
								>
									<span class="i-lucide-history text-gray-400 text-xs shrink-0"></span>
									<span class="truncate">{item}</span>
								</button>
							</li>
						{/each}
					</ul>
				</div>
			{/if}

			<div class="px-2 py-1.5 text-xs text-gray-400 flex flex-wrap gap-2">
				<span>Try:</span>
				{#each ['is:unpaid', 'type:receipt newer_than:3m', 'amount:>100', 'is:untagged'] as ex (ex)}
					<button
						type="button"
						class="font-mono px-2 py-0.5 rounded bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-300 hover:bg-gray-200 dark:hover:bg-gray-700 cursor-pointer"
						onclick={() => {
							query = ex;
							debouncedFetch(ex);
							inputEl?.focus();
						}}
					>
						{ex}
					</button>
				{/each}
			</div>
		{/if}
	</div>

	<div
		class="px-4 py-2 border-t border-gray-100 dark:border-gray-800 flex items-center justify-between text-[11px] text-gray-400"
	>
		<span>↑↓ navigate · ↵ open · Shift+↵ full search</span>
		<a
			href="/search"
			class="text-brand-600 dark:text-brand-400 hover:underline no-underline"
			onclick={() => commandPaletteOpen.close()}
		>
			Advanced Search →
		</a>
	</div>
</dialog>

<style>
	dialog.cmd-dialog[open] {
		display: flex;
		flex-direction: column;
	}

	/* Drops in from the top, where it is anchored */
	dialog.cmd-dialog {
		transform-origin: top center;
	}
</style>
