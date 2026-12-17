<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import {
		askArchive,
		bulkDeleteDocuments,
		bulkReprocessDocuments,
		bulkTagDocuments,
		downloadExportCsv,
		getSearchSuggestions,
		searchDocuments,
		translateSearchQuery,
	} from '$lib/api/documents.js';
	import {
		createSavedSearch,
		deleteSavedSearch,
		listSavedSearches,
		updateSavedSearch,
	} from '$lib/api/savedSearches.js';
	import type {
		AskArchiveResponse,
		SavedSearch,
		SearchFacets,
		SearchMode,
		SearchResultItem,
		SearchSort,
		SearchTerm,
	} from '$lib/types/index.js';
	import SearchQueryInput from '$lib/components/shared/SearchQueryInput.svelte';
	import SearchFilterPopover from '$lib/components/shared/SearchFilterPopover.svelte';
	import ConfirmDialog from '$lib/components/shared/ConfirmDialog.svelte';
	import TagBadge from '$lib/components/tags/TagBadge.svelte';
	import Pagination from '$lib/components/shared/Pagination.svelte';
	import LoadingSpinner from '$lib/components/shared/LoadingSpinner.svelte';
	import EmptyState from '$lib/components/shared/EmptyState.svelte';
	import { formatFileSize, formatDate, formatDocumentType } from '$lib/utils/format.js';
	import {
		OPERATORS,
		TERM_LABELS,
		addTerm,
		highlightWords,
		legacyParamsToQuery,
		removeSpan,
	} from '$lib/utils/searchQuery.js';
	import { documentsListUrl } from '$lib/stores/preferences.js';
	import { recentSearches } from '$lib/stores/search.js';
	import { lightDismiss } from '$lib/utils/dialogLightDismiss.js';
	import { toasts } from '$lib/stores/toast.js';

	let documents = $state<SearchResultItem[]>([]);
	let total = $state(0);
	let terms = $state<SearchTerm[]>([]);
	let errors = $state<string[]>([]);
	let facets = $state<SearchFacets | null>(null);
	let fuzzyFallback = $state(false);
	let didYouMean = $state<string | null>(null);
	let searchModeUsed = $state('keyword');
	let semanticAvailable = $state(false);
	let aiAvailable = $state(false);

	let loading = $state(false);
	let searched = $state(false);
	let showTips = $state(false);
	let showFilterBuilder = $state(false);
	let showFacets = $state(false); // mobile only; always shown on md+
	let tagNames = $state<string[]>([]);
	let companyNames = $state<string[]>([]);

	// Query state
	let query = $state('');
	let resultQuery = $state('');
	let sort = $state<SearchSort>('relevance');
	let mode = $state<SearchMode>('hybrid');
	let offset = $state(0);
	let limit = $state(24);
	let requestId = 0;
	let lastWrittenUrl: string | null = null;

	// AI Natural-language translation state
	let translating = $state(false);
	let translationNote = $state<string | null>(null);

	// Ask AI (RAG Q&A) state
	let activeTab = $state<'search' | 'ask'>('search');
	let askQuestion = $state('');
	let askScope = $state('');
	let asking = $state(false);
	let askResult = $state<AskArchiveResponse | null>(null);

	// Saved & recent searches
	let savedSearches = $state<SavedSearch[]>([]);
	let recent = $state<string[]>([]);
	let saveDialogEl: HTMLDialogElement;
	let saveName = $state('');
	let savePinned = $state(false);
	let savingSearch = $state(false);

	// Bulk actions & selection
	let selectMode = $state(false);
	let selectedIds = $state<Set<string>>(new Set());
	let bulkProcessing = $state(false);
	let showBulkDeleteDialog = $state(false);
	let bulkTagDialogEl: HTMLDialogElement;
	let bulkAddTag = $state('');
	let bulkRemoveTag = $state('');

	// j/k keyboard navigation
	let focusedIndex = $state(-1);
	let pageContainerEl: HTMLDivElement;

	const SORTS: { value: SearchSort; label: string }[] = [
		{ value: 'relevance', label: 'Best match' },
		{ value: 'newest', label: 'Newest first' },
		{ value: 'oldest', label: 'Oldest first' },
		{ value: 'name', label: 'Name' },
	];

	const PLACEHOLDER = 'Search… try tag:bill, type:bill,invoice, amount:>100, company:xfinity';

	const EXAMPLES = [
		'tag:bill is:unpaid',
		'type:bill,invoice due_before:30d',
		'type:receipt amount:>100',
		'company:"rocky mountain" date:2024',
		'insurance -tag:medical',
		'is:untagged',
	];

	const MATCH_FIELD_LABELS: Record<string, string> = {
		title: 'Title',
		company: 'Company',
		tags: 'Tags',
		notes: 'Notes',
		account: 'Account',
		content: 'Text',
	};

	const applied = $derived(
		new Set(terms.filter((t) => !t.negated).map((t) => `${t.key}:${t.value.toLowerCase()}`)),
	);

	const highlightQuery = $derived(highlightWords(resultQuery, terms));

	onMount(() => {
		const unsubRecent = recentSearches.subscribe((v) => (recent = v));

		(async () => {
			try {
				const [suggestions, saved] = await Promise.all([
					getSearchSuggestions(),
					listSavedSearches().catch(() => []),
				]);
				tagNames = suggestions.tags;
				companyNames = suggestions.companies;
				aiAvailable = suggestions.ai_available;
				semanticAvailable = suggestions.semantic_available;
				savedSearches = saved;
			} catch {
				// Autocomplete just won't offer suggestions
			}
		})();

		const handleDocNavigate = (e: Event) => {
			const detail = (e as CustomEvent).detail as { direction: string };
			if (activeTab !== 'search') return;
			if (detail.direction === 'selectAll' && selectMode && documents.length > 0) {
				selectedIds = new Set(documents.map((d) => d.id));
				return;
			}
			if (documents.length === 0) return;
			if (detail.direction === 'next') {
				focusedIndex = Math.min(focusedIndex + 1, documents.length - 1);
				scrollFocusedIntoView();
			} else if (detail.direction === 'prev') {
				focusedIndex = Math.max(focusedIndex - 1, 0);
				scrollFocusedIntoView();
			} else if (detail.direction === 'open' && focusedIndex >= 0 && documents[focusedIndex]) {
				const doc = documents[focusedIndex];
				documentsListUrl.set(buildUrl());
				goto(docHref(doc));
			}
		};

		pageContainerEl?.addEventListener('docnavigate', handleDocNavigate);
		return () => {
			unsubRecent();
			pageContainerEl?.removeEventListener('docnavigate', handleDocNavigate);
		};
	});

	function scrollFocusedIntoView() {
		const el = pageContainerEl?.querySelector(`[data-result-index="${focusedIndex}"]`);
		el?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
	}

	function docHref(doc: SearchResultItem): string {
		return `/documents/${doc.id}${highlightQuery ? `?q=${encodeURIComponent(highlightQuery)}` : ''}`;
	}

	function escapeHtml(value: string): string {
		return value.replace(
			/[&<>"']/g,
			(char) =>
				({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char] ?? char,
		);
	}

	function safeHeadline(headline: string | null): string {
		if (!headline) return '';
		return headline
			.split(/(<mark>.*?<\/mark>)/gis)
			.map((part) =>
				part.startsWith('<mark>') && part.endsWith('</mark>')
					? `<mark>${escapeHtml(part.slice(6, -7))}</mark>`
					: escapeHtml(part),
			)
			.join('');
	}

	function syncFromUrl() {
		const p = $page.url.searchParams;
		query = legacyParamsToQuery(p.get('q') ?? '', p);
		offset = parseInt(p.get('offset') ?? '0') || 0;
		const s = p.get('sort') as SearchSort | null;
		sort = s && SORTS.some((o) => o.value === s) ? s : 'relevance';
		const m = p.get('mode') as SearchMode | null;
		mode = m && ['hybrid', 'keyword', 'semantic'].includes(m) ? m : 'hybrid';
		if (p.get('ask') === '1') {
			activeTab = 'ask';
			if (query.trim()) {
				askQuestion = query.trim();
				void handleAskSubmit();
			}
		}
	}

	function buildUrl(): string {
		const params = new URLSearchParams();
		if (query) params.set('q', query);
		if (sort !== 'relevance') params.set('sort', sort);
		if (mode !== 'hybrid') params.set('mode', mode);
		if (offset > 0) params.set('offset', String(offset));
		const qs = params.toString();
		return qs ? `/search?${qs}` : '/search';
	}

	async function doSearch() {
		const currentRequest = ++requestId;
		lastWrittenUrl = buildUrl();
		goto(lastWrittenUrl, { replaceState: true, noScroll: true, keepFocus: true });

		if (!query.trim()) {
			documents = [];
			total = 0;
			terms = [];
			errors = [];
			facets = null;
			fuzzyFallback = false;
			didYouMean = null;
			searched = false;
			loading = false;
			focusedIndex = -1;
			selectedIds = new Set();
			return;
		}

		loading = true;
		searched = true;
		focusedIndex = -1;
		selectedIds = new Set();
		const q = query;
		try {
			const res = await searchDocuments({ q, sort, mode, offset, limit });
			if (currentRequest !== requestId) return;
			documents = res.documents;
			total = res.total;
			terms = res.terms;
			errors = res.errors;
			facets = res.facets;
			fuzzyFallback = res.fuzzy_fallback;
			didYouMean = res.did_you_mean;
			searchModeUsed = res.search_mode;
			semanticAvailable = res.semantic_available;
			aiAvailable = res.ai_available;
			resultQuery = q;
			recentSearches.add(q);
		} catch (e) {
			if (currentRequest !== requestId) return;
			toasts.error(e instanceof Error ? e.message : 'Search failed');
		} finally {
			if (currentRequest === requestId) loading = false;
		}
	}

	function runQuery(q: string) {
		activeTab = 'search';
		translationNote = null;
		query = q;
		offset = 0;
		doSearch();
	}

	const stale = $derived(loading || query !== resultQuery);

	function refine(key: string, value: string, negated = false) {
		if (loading) return;
		runQuery(addTerm(query, query === resultQuery ? terms : [], key, value, negated));
	}

	function removeTerm(term: SearchTerm) {
		if (stale) return;
		runQuery(removeSpan(resultQuery, term.start, term.end));
	}

	function termLabel(term: SearchTerm): string {
		const value = term.key === 'type' ? formatDocumentType(term.value) : term.value;
		return `${TERM_LABELS[term.key] ?? term.key}: ${value}`;
	}

	function handlePageChange(newOffset: number) {
		offset = newOffset;
		doSearch();
		window.scrollTo({ top: 0 });
	}

	function applyFilterFragment(fragment: string) {
		const next = query.trim() ? `${query.trim()} ${fragment}` : fragment;
		runQuery(next);
	}

	// --- Natural Language -> Operators ---

	async function handleTranslate() {
		if (!query.trim() || translating) return;
		translating = true;
		try {
			const res = await translateSearchQuery(query.trim());
			translationNote = res.explanation || 'Translated to search operators';
			query = res.query;
			offset = 0;
			doSearch();
		} catch (e) {
			toasts.error(e instanceof Error ? e.message : 'Translation failed');
		} finally {
			translating = false;
		}
	}

	// --- Ask Your Archive (RAG Q&A) ---

	async function handleAskSubmit(e?: Event) {
		e?.preventDefault();
		if (!askQuestion.trim() || asking) return;
		asking = true;
		askResult = null;
		try {
			askResult = await askArchive(askQuestion.trim(), askScope.trim() || undefined);
		} catch (e) {
			toasts.error(e instanceof Error ? e.message : 'Failed to answer question');
		} finally {
			asking = false;
		}
	}

	// --- Saved Searches ---

	function openSaveModal() {
		saveName = query.trim().slice(0, 60);
		savePinned = false;
		saveDialogEl?.showModal();
	}

	async function handleSaveSearch(e: Event) {
		e.preventDefault();
		if (!saveName.trim() || !query.trim() || savingSearch) return;
		savingSearch = true;
		try {
			const created = await createSavedSearch({
				name: saveName.trim(),
				query: query.trim(),
				pinned: savePinned,
			});
			savedSearches = [created, ...savedSearches].sort(
				(a, b) => Number(b.pinned) - Number(a.pinned) || a.name.localeCompare(b.name),
			);
			saveDialogEl.close();
			toasts.success(`Saved "${created.name}"`);
		} catch (err) {
			toasts.error(err instanceof Error ? err.message : 'Failed to save search');
		} finally {
			savingSearch = false;
		}
	}

	async function handleTogglePin(saved: SavedSearch) {
		try {
			const updated = await updateSavedSearch(saved.id, { pinned: !saved.pinned });
			savedSearches = savedSearches
				.map((s) => (s.id === saved.id ? updated : s))
				.sort((a, b) => Number(b.pinned) - Number(a.pinned) || a.name.localeCompare(b.name));
		} catch (err) {
			toasts.error(err instanceof Error ? err.message : 'Failed to update saved search');
		}
	}

	async function handleDeleteSaved(saved: SavedSearch) {
		try {
			await deleteSavedSearch(saved.id);
			savedSearches = savedSearches.filter((s) => s.id !== saved.id);
			toasts.success(`Removed "${saved.name}"`);
		} catch (err) {
			toasts.error(err instanceof Error ? err.message : 'Failed to delete saved search');
		}
	}

	// --- Bulk Operations & CSV Export ---

	function toggleSelect(id: string) {
		const next = new Set(selectedIds);
		if (next.has(id)) next.delete(id);
		else next.add(id);
		selectedIds = next;
	}

	function toggleSelectMode() {
		selectMode = !selectMode;
		if (!selectMode) selectedIds = new Set();
	}

	async function handleBulkTagSubmit(e: Event) {
		e.preventDefault();
		const ids = [...selectedIds];
		const add = bulkAddTag
			.split(',')
			.map((t) => t.trim())
			.filter(Boolean);
		const rem = bulkRemoveTag
			.split(',')
			.map((t) => t.trim())
			.filter(Boolean);
		if (ids.length === 0 || (add.length === 0 && rem.length === 0)) return;
		bulkProcessing = true;
		try {
			await bulkTagDocuments({ document_ids: ids, add_tags: add, remove_tags: rem });
			bulkTagDialogEl.close();
			bulkAddTag = '';
			bulkRemoveTag = '';
			toasts.success(`Updated tags on ${ids.length} document${ids.length === 1 ? '' : 's'}`);
			doSearch();
		} catch (err) {
			toasts.error(err instanceof Error ? err.message : 'Bulk tag failed');
		} finally {
			bulkProcessing = false;
		}
	}

	async function handleBulkReprocess() {
		const ids = [...selectedIds];
		if (ids.length === 0) return;
		bulkProcessing = true;
		try {
			const res = await bulkReprocessDocuments({ document_ids: ids });
			toasts.success(res.detail);
			selectedIds = new Set();
		} catch (err) {
			toasts.error(err instanceof Error ? err.message : 'Bulk reprocess failed');
		} finally {
			bulkProcessing = false;
		}
	}

	async function handleBulkDelete() {
		const ids = [...selectedIds];
		if (ids.length === 0) return;
		bulkProcessing = true;
		try {
			const res = await bulkDeleteDocuments({ document_ids: ids });
			showBulkDeleteDialog = false;
			toasts.success(res.detail);
			selectedIds = new Set();
			doSearch();
		} catch (err) {
			toasts.error(err instanceof Error ? err.message : 'Bulk delete failed');
		} finally {
			bulkProcessing = false;
		}
	}

	async function handleExportCsv() {
		try {
			await downloadExportCsv({ q: resultQuery || query });
			toasts.success('Exported search results to CSV');
		} catch (err) {
			toasts.error(err instanceof Error ? err.message : 'CSV export failed');
		}
	}

	$effect(() => {
		const url = $page.url.pathname + $page.url.search;
		untrack(() => {
			if (url === lastWrittenUrl) return;
			syncFromUrl();
			if (activeTab === 'search') doSearch();
		});
	});
</script>

<svelte:head>
	<title>{query ? `"${query}" - Search` : 'Search'} - DocManFu</title>
</svelte:head>

{#snippet facetGroup(title: string, key: string, items: { value: string; count: number }[])}
	{#if items.length > 0}
		<div>
			<h3
				class="text-xs font-semibold uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-1.5"
			>
				{title}
			</h3>
			<ul class="space-y-0.5">
				{#each items as item (item.value)}
					{@const isApplied = applied.has(`${key}:${item.value.toLowerCase()}`)}
					<li class="group flex items-center gap-1 text-sm">
						<button
							class="flex-1 min-w-0 flex items-center justify-between gap-2 px-2 py-1 rounded-md text-left cursor-pointer {isApplied
								? 'bg-brand-50 text-brand-700 dark:bg-brand-900/30 dark:text-brand-300'
								: 'text-gray-700 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-700/50'}"
							disabled={isApplied || loading}
							title="Only show {key}:{item.value}"
							onclick={() => refine(key, item.value)}
						>
							<span class="truncate"
								>{key === 'type' ? formatDocumentType(item.value) : item.value}</span
							>
							<span class="text-xs text-gray-400 tabular-nums">{item.count}</span>
						</button>
						{#if !isApplied}
							<button
								class="opacity-0 group-hover:opacity-100 focus:opacity-100 btn-icon !p-1"
								title="Exclude {key}:{item.value}"
								aria-label="Exclude {item.value}"
								disabled={loading}
								onclick={() => refine(key, item.value, true)}
							>
								<span class="i-lucide-minus text-xs"></span>
							</button>
						{/if}
					</li>
				{/each}
			</ul>
		</div>
	{/if}
{/snippet}

<div class="page-container" bind:this={pageContainerEl}>
	<div class="flex flex-wrap items-center justify-between gap-3 mb-5">
		<h1 class="text-2xl font-bold text-gray-900 dark:text-gray-100">Search Documents</h1>

		{#if aiAvailable}
			<div
				class="inline-flex rounded-lg bg-gray-100 dark:bg-gray-800 p-0.5 border border-gray-200 dark:border-gray-700"
				role="tablist"
			>
				<button
					type="button"
					role="tab"
					aria-selected={activeTab === 'search'}
					class="px-3 py-1.5 rounded-md text-xs font-medium flex items-center gap-1.5 cursor-pointer transition-colors {activeTab ===
					'search'
						? 'bg-white dark:bg-gray-900 text-gray-900 dark:text-gray-100 shadow-sm'
						: 'text-gray-600 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-200'}"
					onclick={() => (activeTab = 'search')}
				>
					<span class="i-lucide-search text-xs"></span>
					Search
				</button>
				<button
					type="button"
					role="tab"
					aria-selected={activeTab === 'ask'}
					class="px-3 py-1.5 rounded-md text-xs font-medium flex items-center gap-1.5 cursor-pointer transition-colors {activeTab ===
					'ask'
						? 'bg-white dark:bg-gray-900 text-brand-700 dark:text-brand-300 shadow-sm'
						: 'text-gray-600 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-200'}"
					onclick={() => {
						activeTab = 'ask';
						if (!askQuestion && query.trim()) askQuestion = query.trim();
					}}
				>
					<span class="i-lucide-sparkles text-xs"></span>
					Ask Archive
				</button>
			</div>
		{/if}
	</div>

	{#if activeTab === 'ask'}
		<!-- Ask Your Archive (Cited RAG Q&A) -->
		<div class="space-y-4">
			<form onsubmit={handleAskSubmit} class="card p-4 space-y-3">
				<div>
					<label
						for="ask-question"
						class="block text-sm font-medium text-gray-700 dark:text-gray-300 mb-1"
					>
						Ask a question across your documents
					</label>
					<div class="flex gap-2">
						<input
							id="ask-question"
							type="text"
							class="input-base flex-1"
							placeholder="e.g. When does my home insurance policy renew and what is the deductible?"
							bind:value={askQuestion}
						/>
						<button
							type="submit"
							class="btn-primary flex items-center gap-1.5 shrink-0"
							disabled={asking || !askQuestion.trim()}
						>
							{#if asking}
								<span class="i-lucide-loader-2 animate-spin"></span>
								Thinking…
							{:else}
								<span class="i-lucide-sparkles"></span>
								Ask
							{/if}
						</button>
					</div>
				</div>
				<div class="flex flex-wrap items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
					<label for="ask-scope" class="shrink-0">Optional filter scope:</label>
					<input
						id="ask-scope"
						type="text"
						class="input-base !w-auto flex-1 min-w-48 font-mono text-xs !py-1"
						placeholder="e.g. type:insurance date:2025"
						bind:value={askScope}
					/>
				</div>
			</form>

			{#if asking}
				<LoadingSpinner />
			{:else if askResult}
				<div class="card p-5 space-y-4">
					<div
						class="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-brand-600 dark:text-brand-400"
					>
						<span class="i-lucide-sparkles"></span>
						Answer from your archive
					</div>
					<div class="text-sm text-gray-800 dark:text-gray-200 whitespace-pre-wrap leading-relaxed">
						{askResult.answer}
					</div>

					{#if askResult.citations.length > 0}
						<div class="pt-3 border-t border-gray-100 dark:border-gray-700 space-y-2">
							<h3
								class="text-xs font-semibold uppercase tracking-wide text-gray-500 dark:text-gray-400"
							>
								Cited Sources ({askResult.citations.length})
							</h3>
							<div class="grid sm:grid-cols-2 gap-2">
								{#each askResult.citations as cite (cite.index)}
									<a
										href="/documents/{cite.document_id}{cite.page_number
											? `?page=${cite.page_number}`
											: ''}"
										class="block p-3 rounded-lg border border-gray-200 dark:border-gray-700 hover:border-brand-400 dark:hover:border-brand-500 no-underline text-inherit transition-colors"
										onclick={() => documentsListUrl.set('/search')}
									>
										<div class="flex items-start gap-2">
											<span
												class="inline-flex items-center justify-center w-5 h-5 rounded-full bg-brand-100 text-brand-700 dark:bg-brand-900/40 dark:text-brand-300 text-xs font-bold shrink-0"
											>
												{cite.index}
											</span>
											<div class="min-w-0 flex-1">
												<div class="text-sm font-medium text-gray-900 dark:text-gray-100 truncate">
													{cite.title}
												</div>
												<div class="text-xs text-gray-500 dark:text-gray-400 flex flex-wrap gap-2">
													{#if cite.company}<span>{cite.company}</span>{/if}
													{#if cite.document_date}<span>{cite.document_date}</span>{/if}
													{#if cite.page_number}<span>Page {cite.page_number}</span>{/if}
												</div>
												<p class="text-xs text-gray-600 dark:text-gray-400 mt-1 line-clamp-2">
													{cite.excerpt}
												</p>
											</div>
										</div>
									</a>
								{/each}
							</div>
						</div>
					{/if}
				</div>
			{/if}
		</div>
	{:else}
		<!-- Standard / Hybrid / Semantic Search -->
		<div class="mb-4 space-y-3">
			<div class="flex flex-wrap sm:flex-nowrap gap-2">
				<div class="flex-1 min-w-0">
					<SearchQueryInput
						bind:value={query}
						tags={tagNames}
						companies={companyNames}
						placeholder={PLACEHOLDER}
						showFilterButton={true}
						filtersOpen={showFilterBuilder}
						onToggleFilters={() => (showFilterBuilder = !showFilterBuilder)}
						onSearch={runQuery}
					/>
				</div>

				<div class="flex items-center gap-1.5 shrink-0">
					{#if aiAvailable && query.trim()}
						<button
							type="button"
							class="btn-secondary flex items-center gap-1.5 text-brand-700 dark:text-brand-300"
							title="Translate natural language into search operators"
							disabled={translating}
							onclick={handleTranslate}
						>
							<span
								class={translating ? 'i-lucide-loader-2 animate-spin' : 'i-lucide-wand-sparkles'}
							></span>
							<span class="hidden lg:inline">AI Query</span>
						</button>
					{/if}

					{#if query.trim()}
						<button
							type="button"
							class="btn-secondary flex items-center gap-1.5"
							title="Save this search as a Smart Folder"
							onclick={openSaveModal}
						>
							<span class="i-lucide-bookmark-plus"></span>
							<span class="hidden md:inline">Save</span>
						</button>
					{/if}

					<button
						type="button"
						class="btn-secondary flex items-center gap-1.5"
						aria-expanded={showTips}
						aria-label="Search tips"
						onclick={() => (showTips = !showTips)}
					>
						<span class="i-lucide-circle-help"></span>
						<span class="hidden sm:inline">Tips</span>
					</button>
				</div>
			</div>

			<SearchFilterPopover
				open={showFilterBuilder}
				tags={tagNames}
				companies={companyNames}
				onApply={applyFilterFragment}
				onClose={() => (showFilterBuilder = false)}
			/>

			{#if translationNote}
				<div
					class="flex items-center justify-between gap-2 px-3 py-2 rounded-lg bg-brand-50 dark:bg-brand-900/20 border border-brand-200 dark:border-brand-800 text-xs text-brand-800 dark:text-brand-200"
				>
					<span class="flex items-center gap-1.5">
						<span class="i-lucide-wand-sparkles shrink-0"></span>
						{translationNote}
					</span>
					<button
						type="button"
						class="text-brand-500 hover:text-brand-700 cursor-pointer"
						aria-label="Dismiss"
						onclick={() => (translationNote = null)}
					>
						<span class="i-lucide-x"></span>
					</button>
				</div>
			{/if}

			{#if showTips}
				<div class="card p-4 text-sm">
					<p class="text-gray-600 dark:text-gray-400 mb-3">
						Combine words with operators. Prefix with <code class="font-mono">-</code> to exclude,
						wrap multi-word values in quotes, and comma-separate values for OR (<code
							class="font-mono">type:bill,invoice</code
						>).
					</p>
					<div class="grid sm:grid-cols-2 lg:grid-cols-3 gap-x-4 gap-y-1">
						{#each OPERATORS as op (op.key)}
							<button
								class="flex items-baseline gap-2 text-left px-2 py-1 rounded hover:bg-gray-50 dark:hover:bg-gray-700/50 cursor-pointer"
								onclick={() => runQuery(op.example)}
							>
								<code class="font-mono text-xs text-brand-600 dark:text-brand-400 shrink-0"
									>{op.example}</code
								>
								<span class="text-xs text-gray-500 dark:text-gray-400 truncate"
									>{op.description}</span
								>
							</button>
						{/each}
					</div>
				</div>
			{/if}

			{#if terms.length > 0 || errors.length > 0}
				<div class="flex flex-wrap items-center gap-2">
					{#each terms as term (`${term.start}-${term.end}`)}
						<span
							class="inline-flex items-center gap-1 pl-2.5 pr-1 py-0.5 rounded-full text-xs font-medium {term.negated
								? 'bg-red-50 text-red-700 dark:bg-red-900/30 dark:text-red-300'
								: 'bg-brand-50 text-brand-700 dark:bg-brand-900/30 dark:text-brand-300'}"
						>
							{#if term.negated}<span class="i-lucide-ban text-[11px]"></span>{/if}
							{termLabel(term)}
							<button
								class="p-0.5 rounded-full hover:bg-black/10 dark:hover:bg-white/10 cursor-pointer"
								aria-label="Remove {termLabel(term)}"
								disabled={stale}
								onclick={() => removeTerm(term)}
							>
								<span class="i-lucide-x text-[11px] block"></span>
							</button>
						</span>
					{/each}
					{#each errors as error (error)}
						<span class="inline-flex items-center gap-1 text-xs text-amber-700 dark:text-amber-400">
							<span class="i-lucide-triangle-alert"></span>
							{error}
						</span>
					{/each}
				</div>
			{/if}

			{#if searched && !loading && (fuzzyFallback || didYouMean)}
				<div
					class="flex flex-wrap items-center gap-2 px-3 py-2 rounded-lg bg-amber-50 dark:bg-amber-900/20 border border-amber-200 dark:border-amber-800 text-xs text-amber-800 dark:text-amber-200"
				>
					<span class="i-lucide-sparkles shrink-0"></span>
					{#if fuzzyFallback}
						<span>Showing approximate / typo-tolerant matches.</span>
					{/if}
					{#if didYouMean}
						<span>
							Did you mean
							<button
								type="button"
								class="font-semibold underline cursor-pointer hover:text-amber-950 dark:hover:text-amber-100"
								onclick={() => runQuery(didYouMean!)}
							>
								{didYouMean}
							</button>?
						</span>
					{/if}
				</div>
			{/if}
		</div>

		{#if !searched}
			<!-- Search Home: Saved Searches + Recent + Examples -->
			<div class="space-y-6">
				{#if savedSearches.length > 0}
					<section>
						<h2
							class="text-xs font-semibold uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2.5 flex items-center gap-1.5"
						>
							<span class="i-lucide-bookmark"></span>
							Saved Searches (Smart Folders)
						</h2>
						<div class="grid sm:grid-cols-2 lg:grid-cols-3 gap-2.5">
							{#each savedSearches as saved (saved.id)}
								<div
									class="card p-3 flex items-start justify-between gap-2 hover:shadow-md transition-shadow"
								>
									<button
										type="button"
										class="flex-1 min-w-0 text-left cursor-pointer"
										onclick={() => runQuery(saved.query)}
									>
										<div class="text-sm font-medium text-gray-900 dark:text-gray-100 truncate">
											{saved.name}
										</div>
										<code
											class="text-xs font-mono text-gray-500 dark:text-gray-400 block truncate mt-0.5"
											>{saved.query}</code
										>
									</button>
									<div class="flex items-center gap-0.5 shrink-0">
										<button
											type="button"
											class="btn-icon !p-1"
											title={saved.pinned ? 'Unpin' : 'Pin to top'}
											onclick={() => handleTogglePin(saved)}
										>
											<span
												class="i-lucide-pin text-xs {saved.pinned
													? 'text-brand-600 dark:text-brand-400'
													: 'text-gray-400'}"
											></span>
										</button>
										<button
											type="button"
											class="btn-icon !p-1 text-gray-400 hover:text-red-500"
											title="Delete saved search"
											onclick={() => handleDeleteSaved(saved)}
										>
											<span class="i-lucide-trash-2 text-xs"></span>
										</button>
									</div>
								</div>
							{/each}
						</div>
					</section>
				{/if}

				{#if recent.length > 0}
					<section>
						<div class="flex items-center justify-between mb-2">
							<h2
								class="text-xs font-semibold uppercase tracking-wide text-gray-500 dark:text-gray-400 flex items-center gap-1.5"
							>
								<span class="i-lucide-history"></span>
								Recent Searches
							</h2>
							<button
								type="button"
								class="text-xs text-gray-400 hover:text-gray-600 dark:hover:text-gray-200 cursor-pointer"
								onclick={() => recentSearches.clear()}
							>
								Clear
							</button>
						</div>
						<div class="flex flex-wrap gap-2">
							{#each recent as item (item)}
								<span
									class="inline-flex items-center gap-1 pl-2.5 pr-1 py-1 rounded-full bg-gray-100 dark:bg-gray-800 text-xs font-mono text-gray-700 dark:text-gray-200"
								>
									<button
										type="button"
										class="cursor-pointer hover:text-brand-600 dark:hover:text-brand-400"
										onclick={() => runQuery(item)}
									>
										{item}
									</button>
									<button
										type="button"
										class="p-0.5 rounded-full hover:bg-black/10 dark:hover:bg-white/10 cursor-pointer text-gray-400"
										aria-label="Remove recent search"
										onclick={() => recentSearches.remove(item)}
									>
										<span class="i-lucide-x text-[10px] block"></span>
									</button>
								</span>
							{/each}
						</div>
					</section>
				{/if}

				<EmptyState
					icon="i-lucide-search"
					title="Search your documents"
					description="Weighted full-text, typo-tolerant fuzzy matching, Gmail-style operators, and semantic search."
				/>
				<div class="flex flex-wrap justify-center gap-2 -mt-4">
					{#each EXAMPLES as example (example)}
						<button
							class="font-mono text-xs px-2.5 py-1 rounded-full bg-gray-100 text-gray-700 hover:bg-gray-200 dark:bg-gray-700 dark:text-gray-200 dark:hover:bg-gray-600 cursor-pointer"
							onclick={() => runQuery(example)}
						>
							{example}
						</button>
					{/each}
				</div>
			</div>
		{:else}
			<div class="flex flex-col md:flex-row gap-6">
				{#if facets && total > 0}
					<button
						class="md:hidden btn-secondary flex items-center justify-center gap-1.5 text-sm"
						aria-expanded={showFacets}
						onclick={() => (showFacets = !showFacets)}
					>
						<span class="i-lucide-sliders-horizontal"></span>
						{showFacets ? 'Hide filters' : 'Refine results'}
					</button>
					<aside
						class="md:w-56 shrink-0 space-y-5 {showFacets ? '' : 'hidden md:block'}"
						aria-label="Refine results"
					>
						{@render facetGroup('Type', 'type', facets.types)}
						{@render facetGroup('Company', 'company', facets.companies ?? [])}
						{@render facetGroup('Tags', 'tag', facets.tags)}
						{@render facetGroup('Year', 'date', facets.years)}
					</aside>
				{/if}

				<div class="flex-1 min-w-0">
					<!-- Results toolbar -->
					<div class="flex flex-wrap items-center justify-between gap-2 mb-4">
						<div class="flex items-center gap-2 text-sm text-gray-500 dark:text-gray-400">
							{#if !loading}
								<span>{total} result{total === 1 ? '' : 's'}</span>
								{#if searchModeUsed === 'hybrid'}
									<span
										class="badge bg-brand-50 text-brand-700 dark:bg-brand-900/30 dark:text-brand-300 text-[11px]"
									>
										Hybrid AI
									</span>
								{:else if searchModeUsed === 'semantic'}
									<span
										class="badge bg-brand-50 text-brand-700 dark:bg-brand-900/30 dark:text-brand-300 text-[11px]"
									>
										Semantic
									</span>
								{:else if searchModeUsed === 'fuzzy'}
									<span
										class="badge bg-amber-50 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300 text-[11px]"
									>
										Fuzzy
									</span>
								{/if}
							{/if}
						</div>

						<div class="flex flex-wrap items-center gap-2">
							{#if semanticAvailable}
								<select
									class="input-base !w-auto text-xs !py-1.5"
									bind:value={mode}
									onchange={() => {
										offset = 0;
										doSearch();
									}}
									aria-label="Search mode"
								>
									<option value="hybrid">Hybrid (Keyword + AI)</option>
									<option value="keyword">Keyword only</option>
									<option value="semantic">Semantic only</option>
								</select>
							{/if}

							{#if total > 0}
								<button
									type="button"
									class="btn-secondary btn-sm flex items-center gap-1"
									onclick={toggleSelectMode}
								>
									<span class="i-lucide-check-square text-xs"></span>
									{selectMode ? 'Done' : 'Select'}
								</button>

								<button
									type="button"
									class="btn-secondary btn-sm flex items-center gap-1"
									title="Export matching search results as CSV"
									onclick={handleExportCsv}
								>
									<span class="i-lucide-download text-xs"></span>
									<span class="hidden sm:inline">CSV</span>
								</button>
							{/if}

							<select
								class="input-base !w-auto text-sm !py-1.5"
								bind:value={sort}
								onchange={() => {
									offset = 0;
									doSearch();
								}}
								aria-label="Sort results"
							>
								{#each SORTS as option (option.value)}
									<option value={option.value}>{option.label}</option>
								{/each}
							</select>
						</div>
					</div>

					<!-- Bulk action toolbar -->
					{#if selectMode}
						<div
							class="card p-3 mb-4 flex flex-wrap items-center justify-between gap-2 bg-brand-50/60 dark:bg-brand-900/20 border-brand-200 dark:border-brand-800"
						>
							<div class="flex items-center gap-3 text-sm">
								<span class="font-medium text-brand-800 dark:text-brand-200">
									{selectedIds.size} selected
								</span>
								<button
									type="button"
									class="text-xs text-brand-600 dark:text-brand-400 hover:underline cursor-pointer"
									onclick={() => (selectedIds = new Set(documents.map((d) => d.id)))}
								>
									Select page ({documents.length})
								</button>
								{#if selectedIds.size > 0}
									<button
										type="button"
										class="text-xs text-gray-500 hover:underline cursor-pointer"
										onclick={() => (selectedIds = new Set())}
									>
										Clear
									</button>
								{/if}
							</div>
							<div class="flex items-center gap-1.5">
								<button
									type="button"
									class="btn-secondary btn-sm flex items-center gap-1"
									disabled={selectedIds.size === 0 || bulkProcessing}
									onclick={() => bulkTagDialogEl?.showModal()}
								>
									<span class="i-lucide-tags text-xs"></span>
									Tag
								</button>
								<button
									type="button"
									class="btn-secondary btn-sm flex items-center gap-1"
									disabled={selectedIds.size === 0 || bulkProcessing}
									onclick={handleBulkReprocess}
								>
									<span class="i-lucide-refresh-cw text-xs"></span>
									Reprocess
								</button>
								<button
									type="button"
									class="btn-danger btn-sm flex items-center gap-1"
									disabled={selectedIds.size === 0 || bulkProcessing}
									onclick={() => (showBulkDeleteDialog = true)}
								>
									<span class="i-lucide-trash-2 text-xs"></span>
									Delete
								</button>
							</div>
						</div>
					{/if}

					{#if loading}
						<LoadingSpinner />
					{:else if documents.length === 0}
						<EmptyState
							icon="i-lucide-search-x"
							title="No results found"
							description="Try fewer filters, a different word, or click AI Query to translate natural language."
						/>
					{:else}
						<div class="space-y-3 mb-6">
							{#each documents as doc, idx (doc.id)}
								{@const isSelected = selectedIds.has(doc.id)}
								{@const isFocused = focusedIndex === idx}
								<div
									data-result-index={idx}
									class="card hover:shadow-md transition-shadow p-4 flex items-start gap-3 {isFocused
										? 'ring-2 ring-brand-500'
										: ''} {isSelected ? 'bg-brand-50/40 dark:bg-brand-900/15' : ''}"
								>
									{#if selectMode}
										<input
											type="checkbox"
											class="mt-1.5 cursor-pointer"
											checked={isSelected}
											aria-label="Select {doc.ai_generated_name || doc.original_name}"
											onchange={() => toggleSelect(doc.id)}
										/>
									{/if}

									<a
										href={docHref(doc)}
										class="flex items-start gap-3 flex-1 min-w-0 no-underline text-inherit"
										onclick={() => documentsListUrl.set(buildUrl())}
									>
										<div
											class="flex-shrink-0 w-10 h-10 rounded-lg bg-brand-50 dark:bg-brand-900/30 flex items-center justify-center"
										>
											<span class="i-lucide-file-text text-brand-600 dark:text-brand-400"></span>
										</div>
										<div class="flex-1 min-w-0">
											<h3 class="text-sm font-medium text-gray-900 dark:text-gray-100 truncate">
												{#if doc.title_headline}
													{@html safeHeadline(doc.title_headline)}
												{:else}
													{doc.ai_generated_name || doc.original_name}
												{/if}
											</h3>
											<div
												class="flex flex-wrap items-center gap-2 mt-1 text-xs text-gray-500 dark:text-gray-400"
											>
												{#if doc.document_type}
													<span
														class="badge bg-gray-100 text-gray-600 dark:bg-gray-700 dark:text-gray-300"
													>
														{formatDocumentType(doc.document_type)}
													</span>
												{/if}
												{#if doc.company}
													<span class="font-medium text-gray-700 dark:text-gray-300"
														>{doc.company}</span
													>
												{/if}
												{#if doc.amount}
													<span
														class="badge bg-emerald-50 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300 font-mono"
													>
														{doc.amount}
													</span>
												{/if}
												{#if doc.document_date}
													<span title="Document date"
														>{formatDate(`${doc.document_date}T00:00:00`)}</span
													>
												{/if}
												<span>{formatFileSize(doc.file_size)}</span>
											</div>

											{#if doc.headline}
												<p class="text-sm text-gray-600 dark:text-gray-400 mt-2 leading-relaxed">
													{@html safeHeadline(doc.headline)}
												</p>
											{/if}

											<div class="flex flex-wrap items-center gap-1.5 mt-2">
												{#each doc.tags.slice(0, 5) as tag (tag.id)}
													<TagBadge {tag} />
												{/each}
												{#if doc.tags.length > 5}
													<span class="text-xs text-gray-400">+{doc.tags.length - 5}</span>
												{/if}
												{#if doc.matched_in && doc.matched_in.length > 0}
													<span class="ml-auto text-[11px] text-gray-400 dark:text-gray-500">
														Matched: {doc.matched_in
															.map((f) => MATCH_FIELD_LABELS[f] ?? f)
															.join(', ')}
													</span>
												{/if}
											</div>
										</div>
									</a>
								</div>
							{/each}
						</div>

						<Pagination {total} {offset} {limit} onchange={handlePageChange} />
					{/if}
				</div>
			</div>
		{/if}
	{/if}
</div>

<!-- Native Save Search Modal Dialog -->
<dialog
	bind:this={saveDialogEl}
	use:lightDismiss
	{...{ closedby: 'any' } as Record<string, string>}
	aria-labelledby="save-search-title"
	onclose={() => (saveDialogEl.returnValue = '')}
	class="m-auto p-6 rounded-xl bg-white dark:bg-gray-800 border border-gray-200 dark:border-gray-700 shadow-xl w-[min(420px,calc(100vw-2rem))] text-gray-900 dark:text-gray-100"
>
	<h1 id="save-search-title" class="text-lg font-semibold mb-3">Save Search</h1>
	<form onsubmit={handleSaveSearch} class="space-y-4">
		<label class="block">
			<span class="block text-xs font-medium text-gray-500 dark:text-gray-400 mb-1"
				>Smart Folder Name</span
			>
			<input
				type="text"
				class="input-base"
				required
				maxlength="100"
				placeholder="e.g. 2025 Tax Receipts"
				bind:value={saveName}
			/>
		</label>
		<div class="text-xs text-gray-500 dark:text-gray-400">
			Query: <code class="font-mono text-brand-600 dark:text-brand-400">{query}</code>
		</div>
		<label class="inline-flex items-center gap-2 text-sm cursor-pointer">
			<input type="checkbox" bind:checked={savePinned} />
			<span>Pin to top of Saved Searches</span>
		</label>
		<div class="flex justify-end gap-2 pt-2">
			<button type="button" class="btn-secondary" onclick={() => saveDialogEl.close()}
				>Cancel</button
			>
			<button type="submit" class="btn-primary" disabled={savingSearch || !saveName.trim()}>
				{savingSearch ? 'Saving…' : 'Save'}
			</button>
		</div>
	</form>
</dialog>

<!-- Native Bulk Tag Modal Dialog -->
<dialog
	bind:this={bulkTagDialogEl}
	use:lightDismiss
	{...{ closedby: 'any' } as Record<string, string>}
	aria-labelledby="bulk-tag-title"
	onclose={() => (bulkTagDialogEl.returnValue = '')}
	class="m-auto p-6 rounded-xl bg-white dark:bg-gray-800 border border-gray-200 dark:border-gray-700 shadow-xl w-[min(420px,calc(100vw-2rem))] text-gray-900 dark:text-gray-100"
>
	<h1 id="bulk-tag-title" class="text-lg font-semibold mb-3">
		Tag {selectedIds.size} Document{selectedIds.size === 1 ? '' : 's'}
	</h1>
	<form onsubmit={handleBulkTagSubmit} class="space-y-4">
		<label class="block">
			<span class="block text-xs font-medium text-gray-500 dark:text-gray-400 mb-1"
				>Add tags (comma-separated)</span
			>
			<input
				type="text"
				class="input-base"
				placeholder="e.g. tax-2025, reviewed"
				bind:value={bulkAddTag}
			/>
		</label>
		<label class="block">
			<span class="block text-xs font-medium text-gray-500 dark:text-gray-400 mb-1"
				>Remove tags (comma-separated)</span
			>
			<input type="text" class="input-base" placeholder="e.g. inbox" bind:value={bulkRemoveTag} />
		</label>
		<div class="flex justify-end gap-2 pt-2">
			<button type="button" class="btn-secondary" onclick={() => bulkTagDialogEl.close()}
				>Cancel</button
			>
			<button
				type="submit"
				class="btn-primary"
				disabled={bulkProcessing || (!bulkAddTag.trim() && !bulkRemoveTag.trim())}
			>
				{bulkProcessing ? 'Updating…' : 'Apply Tags'}
			</button>
		</div>
	</form>
</dialog>

<ConfirmDialog
	open={showBulkDeleteDialog}
	title="Delete {selectedIds.size} Documents"
	message="This will soft-delete the selected documents. They will no longer appear in search results."
	confirmLabel={bulkProcessing ? 'Deleting…' : 'Delete'}
	onconfirm={handleBulkDelete}
	oncancel={() => (showBulkDeleteDialog = false)}
/>
