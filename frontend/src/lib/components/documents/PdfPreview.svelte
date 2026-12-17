<script lang="ts">
	import { onMount, tick } from 'svelte';
	import { get } from 'svelte/store';
	import * as pdfjsLib from 'pdfjs-dist';
	import { TextLayer } from 'pdfjs-dist';
	import pdfjsWorker from 'pdfjs-dist/build/pdf.worker.min.mjs?url';
	import { auth } from '$lib/stores/auth.js';
	import ConfirmDialog from '$lib/components/shared/ConfirmDialog.svelte';

	pdfjsLib.GlobalWorkerOptions.workerSrc = pdfjsWorker;

	interface Props {
		src: string;
		highlight?: string;
		initialPage?: number | null;
		ondownload?: () => void;
		/** Permanently remove pages (1-based). Enables the "Remove pages" mode. */
		ondeletepages?: (pages: number[]) => Promise<void>;
	}
	let { src, highlight = '', initialPage = null, ondownload, ondeletepages }: Props = $props();
	let viewport = $state<HTMLDivElement>();
	let canvasContainer = $state<HTMLDivElement>();
	let findInput = $state<HTMLInputElement>();

	let loading = $state(true);
	let error = $state('');
	let pageCount = $state(0);
	let matchCount = $state(0);
	let activeMatchIdx = $state(-1);
	let findOpen = $state(false);
	let findQuery = $state('');
	let zoom = $state(1);

	// "Remove pages" mode: mark pages, then delete them in one rewrite of the file
	let removing = $state(false);
	let marked = $state<number[]>([]);
	let blankPages = $state<number[]>([]);
	let confirmOpen = $state(false);
	let deleting = $state(false);
	let markedSorted = $derived([...marked].sort((a, b) => a - b));
	let keepsAPage = $derived(marked.length < pageCount);
	let unmarkedBlank = $derived(blankPages.filter((p) => !marked.includes(p)));

	let pdf: pdfjsLib.PDFDocumentProxy | undefined;
	let resizeObserver: ResizeObserver | undefined;
	let renderVersion = 0;
	let lastRenderedWidth = 0;
	let activeRenderWidth = 0;
	let renderTimer: ReturnType<typeof setTimeout> | undefined;
	let matchEls: HTMLElement[] = [];
	let scrolledInitially = false;
	/** Bumped after each page is added, so the marked-state effect reaches new pages */
	let renderCount = $state(0);

	// Initialize findQuery from incoming highlight prop
	$effect(() => {
		if (highlight && !findQuery && !findOpen) {
			findQuery = highlight;
		}
	});

	function applyHighlights(shouldScroll = false) {
		if (!canvasContainer) return;
		matchEls = [];
		const q = findQuery.trim().toLowerCase();
		const words = q ? q.split(/\s+/).filter(Boolean) : [];

		for (const span of canvasContainer.querySelectorAll<HTMLElement>('.textLayer span')) {
			span.classList.remove('highlight', 'highlight-active');
			if (words.length > 0) {
				const text = span.textContent?.toLowerCase() ?? '';
				if (words.some((word) => text.includes(word))) {
					span.classList.add('highlight');
					matchEls.push(span);
				}
			}
		}

		matchCount = matchEls.length;
		if (matchEls.length > 0) {
			const idx = activeMatchIdx >= 0 && activeMatchIdx < matchEls.length ? activeMatchIdx : 0;
			focusMatch(idx, shouldScroll);
		} else {
			activeMatchIdx = -1;
		}
	}

	function focusMatch(index: number, scroll = true) {
		if (matchEls.length === 0) return;
		const wrapped = ((index % matchEls.length) + matchEls.length) % matchEls.length;
		for (const el of matchEls) el.classList.remove('highlight-active');
		const target = matchEls[wrapped];
		target.classList.add('highlight-active');
		activeMatchIdx = wrapped;
		if (scroll) {
			target.scrollIntoView({ behavior: 'smooth', block: 'center' });
		}
	}

	function nextMatch() {
		focusMatch(activeMatchIdx + 1, true);
	}

	function prevMatch() {
		focusMatch(activeMatchIdx - 1, true);
	}

	function scrollToPage(pageNum: number) {
		const pageEl = canvasContainer?.querySelector<HTMLElement>(`[data-page-number="${pageNum}"]`);
		pageEl?.scrollIntoView({ behavior: 'smooth', block: 'start' });
	}

	async function openFind() {
		findOpen = true;
		await tick();
		findInput?.focus();
		findInput?.select();
	}

	function clearFind() {
		findQuery = '';
		findOpen = false;
		activeMatchIdx = -1;
		applyHighlights(false);
	}

	function handleFindKeydown(e: KeyboardEvent) {
		if (e.key === 'Enter') {
			e.preventDefault();
			if (e.shiftKey) prevMatch();
			else nextMatch();
		} else if (e.key === 'Escape') {
			e.preventDefault();
			findOpen = false;
		}
	}

	function handleWindowKeydown(e: KeyboardEvent) {
		if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'f') {
			e.preventDefault();
			openFind();
		}
	}

	function scheduleRender(force = false) {
		if (!viewport || !pdf) return;
		const width = Math.floor(viewport.clientWidth);
		if (!width || (!force && (width === lastRenderedWidth || width === activeRenderWidth))) return;
		if (renderTimer !== undefined) clearTimeout(renderTimer);
		renderTimer = setTimeout(() => {
			renderTimer = undefined;
			void renderPages(width);
		}, 0);
	}

	/** The remove-mode controls drawn over each page (hidden until the mode is on). */
	function buildPageControls(number: number): HTMLElement {
		const controls = document.createElement('div');
		controls.className = 'page-controls';
		const chip = document.createElement('span');
		chip.className = 'page-blank-chip';
		chip.textContent = 'Looks blank';
		const btn = document.createElement('button');
		btn.type = 'button';
		btn.className = 'page-mark press';
		btn.innerHTML =
			'<span class="i-lucide-trash-2 page-mark-icon" aria-hidden="true"></span><span class="page-mark-label">Remove</span>';
		btn.addEventListener('click', () => toggleMark(number));
		const veil = document.createElement('div');
		veil.className = 'page-veil';
		veil.setAttribute('aria-hidden', 'true'); // the button's pressed state carries this
		veil.innerHTML = `<span class="i-lucide-trash-2" aria-hidden="true"></span>Page ${number} will be removed`;
		controls.append(chip, btn);
		const frag = document.createElement('div');
		frag.className = 'page-overlay';
		frag.append(veil, controls);
		return frag;
	}

	async function renderPages(width: number) {
		if (!pdf || !canvasContainer || !width) return;
		const version = ++renderVersion;
		activeRenderWidth = width;
		canvasContainer.replaceChildren();
		const dpr = window.devicePixelRatio || 1;

		for (let number = 1; number <= pdf.numPages; number++) {
			const page = await pdf.getPage(number);
			if (version !== renderVersion) return;
			const base = page.getViewport({ scale: 1 });
			const pageViewport = page.getViewport({ scale: (width / base.width) * zoom });
			const pageDiv = document.createElement('div');
			pageDiv.className = 'pdf-page shadow-sm';
			pageDiv.dataset.pageNumber = String(number);
			pageDiv.style.width = `${Math.floor(pageViewport.width)}px`;
			pageDiv.style.height = `${Math.floor(pageViewport.height)}px`;
			const canvas = document.createElement('canvas');
			canvas.width = Math.floor(pageViewport.width * dpr);
			canvas.height = Math.floor(pageViewport.height * dpr);
			canvas.style.width = `${Math.floor(pageViewport.width)}px`;
			canvas.style.height = `${Math.floor(pageViewport.height)}px`;
			pageDiv.appendChild(canvas);
			const layer = document.createElement('div');
			layer.className = 'textLayer';
			pageDiv.appendChild(layer);
			if (ondeletepages) pageDiv.appendChild(buildPageControls(number));
			canvasContainer.appendChild(pageDiv);
			const context = canvas.getContext('2d')!;
			context.scale(dpr, dpr);
			await page.render({ canvas, canvasContext: context, viewport: pageViewport }).promise;
			if (version !== renderVersion) return;
			const textContent = await page.getTextContent();
			await new TextLayer({
				textContentSource: textContent,
				container: layer,
				viewport: pageViewport,
			}).render();
			if (version !== renderVersion) return;
			if (ondeletepages) {
				const text = textContent.items.map((item) => ('str' in item ? item.str : '')).join('');
				checkBlank(number, canvas, text);
			}
			renderCount++;
		}

		if (version !== renderVersion) return;
		lastRenderedWidth = width;
		activeRenderWidth = 0;
		loading = false;

		applyHighlights(!scrolledInitially && Boolean(findQuery.trim()));
		if (!scrolledInitially && initialPage && initialPage >= 1 && !findQuery.trim()) {
			scrollToPage(initialPage);
		}
		scrolledInitially = true;
	}

	/**
	 * A page "looks blank" when it carries almost no text and almost no ink. Text
	 * alone isn't enough (a photo has no text) and ink alone isn't enough (a faint
	 * scan border has some), so both must agree. Measured once per page.
	 */
	const blankChecked = new Set<number>();
	function checkBlank(number: number, canvas: HTMLCanvasElement, text: string) {
		if (blankChecked.has(number)) return;
		blankChecked.add(number);
		if (text.replace(/\s/g, '').length > 3) return;
		const probe = document.createElement('canvas');
		probe.width = 96;
		probe.height = Math.max(1, Math.round((96 * canvas.height) / canvas.width));
		const ctx = probe.getContext('2d', { willReadFrequently: true });
		if (!ctx) return;
		ctx.drawImage(canvas, 0, 0, probe.width, probe.height);
		const { data } = ctx.getImageData(0, 0, probe.width, probe.height);
		let ink = 0;
		for (let i = 0; i < data.length; i += 4) {
			const luminance = 0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2];
			if (luminance < 200) ink++;
		}
		if (ink / (data.length / 4) < 0.005) blankPages = [...blankPages, number];
	}

	function toggleMark(number: number) {
		marked = marked.includes(number) ? marked.filter((p) => p !== number) : [...marked, number];
	}

	function startRemoving() {
		removing = true;
		marked = [];
	}

	function stopRemoving() {
		removing = false;
		marked = [];
	}

	async function confirmDelete() {
		if (!ondeletepages || marked.length === 0 || !keepsAPage) return;
		deleting = true;
		try {
			await ondeletepages(markedSorted);
			confirmOpen = false;
			stopRemoving();
		} catch {
			// The caller reports the error; stay in remove mode so nothing is lost
			confirmOpen = false;
		} finally {
			deleting = false;
		}
	}

	function formatPageList(pages: number[]): string {
		if (pages.length === 1) return `Page ${pages[0]}`;
		return `Pages ${pages.slice(0, -1).join(', ')} and ${pages[pages.length - 1]}`;
	}

	// Pages are drawn imperatively, so mirror the marked state onto their DOM
	$effect(() => {
		const set = new Set(marked);
		const blank = new Set(blankPages);
		void renderCount;
		for (const el of canvasContainer?.querySelectorAll<HTMLElement>('.pdf-page') ?? []) {
			const n = Number(el.dataset.pageNumber);
			el.toggleAttribute('data-marked', set.has(n));
			el.toggleAttribute('data-blank', blank.has(n));
			const btn = el.querySelector<HTMLButtonElement>('.page-mark');
			if (btn) {
				btn.setAttribute('aria-pressed', String(set.has(n)));
				btn.setAttribute(
					'aria-label',
					set.has(n) ? `Keep page ${n}` : `Mark page ${n} for removal`,
				);
				btn.querySelector('.page-mark-label')!.textContent = set.has(n) ? 'Keep' : 'Remove';
			}
		}
	});

	function setZoom(value: number) {
		zoom = value;
		scheduleRender(true);
	}

	onMount(() => {
		(async () => {
			try {
				const state = get(auth);
				const httpHeaders: Record<string, string> = {};
				if (state.accessToken) httpHeaders.Authorization = `Bearer ${state.accessToken}`;
				pdf = await pdfjsLib.getDocument({ url: src, httpHeaders }).promise;
				pageCount = pdf.numPages;
				scheduleRender(true);
				resizeObserver = new ResizeObserver(() => scheduleRender());
				resizeObserver.observe(viewport!);
			} catch (e) {
				error = e instanceof Error ? e.message : 'Failed to load PDF';
				loading = false;
			}
		})();
		return () => {
			renderVersion++;
			if (renderTimer !== undefined) clearTimeout(renderTimer);
			resizeObserver?.disconnect();
			pdf?.destroy();
		};
	});
</script>

<svelte:window onkeydown={handleWindowKeydown} />

<div class="flex flex-col h-full min-h-0 bg-gray-100 dark:bg-gray-900 rounded-lg overflow-hidden">
	<div
		class="flex flex-wrap items-center gap-x-3 gap-y-2 px-3 py-2 border-b border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-800 text-sm text-gray-500 dark:text-gray-400"
	>
		{#if pageCount > 0}<span class="inline-flex items-center"
				><span class="i-lucide-file-text mr-1"></span>{pageCount}
				{pageCount === 1 ? 'page' : 'pages'}</span
			>{/if}

		<!-- Find / match navigation -->
		{#if findOpen}
			<div
				class="flex items-center gap-1 px-2 py-0.5 rounded-md border border-gray-300 dark:border-gray-600 bg-gray-50 dark:bg-gray-900"
			>
				<span class="i-lucide-search text-xs text-gray-400"></span>
				<input
					bind:this={findInput}
					type="text"
					class="w-32 sm:w-44 bg-transparent text-xs text-gray-900 dark:text-gray-100 focus:outline-none"
					placeholder="Find in PDF…"
					value={findQuery}
					oninput={(e) => {
						findQuery = (e.target as HTMLInputElement).value;
						activeMatchIdx = 0;
						applyHighlights(true);
					}}
					onkeydown={handleFindKeydown}
				/>
				{#if findQuery.trim()}
					<span class="text-xs tabular-nums text-amber-600 dark:text-amber-400 px-1">
						{matchCount > 0 ? `${activeMatchIdx + 1}/${matchCount}` : '0'}
					</span>
					<button
						type="button"
						class="p-0.5 hover:text-gray-800 dark:hover:text-gray-200 cursor-pointer disabled:opacity-40"
						title="Previous match (Shift+Enter)"
						aria-label="Previous match"
						disabled={matchCount === 0}
						onclick={prevMatch}
					>
						<span class="i-lucide-chevron-up text-xs block"></span>
					</button>
					<button
						type="button"
						class="p-0.5 hover:text-gray-800 dark:hover:text-gray-200 cursor-pointer disabled:opacity-40"
						title="Next match (Enter)"
						aria-label="Next match"
						disabled={matchCount === 0}
						onclick={nextMatch}
					>
						<span class="i-lucide-chevron-down text-xs block"></span>
					</button>
				{/if}
				<button
					type="button"
					class="p-0.5 text-gray-400 hover:text-gray-600 dark:hover:text-gray-300 cursor-pointer"
					title="Clear highlights and close"
					aria-label="Close find bar"
					onclick={clearFind}
				>
					<span class="i-lucide-x text-xs block"></span>
				</button>
			</div>
		{:else if matchCount > 0}
			<div class="inline-flex items-center gap-1 text-xs">
				<button
					type="button"
					class="text-amber-600 dark:text-amber-400 font-medium hover:underline cursor-pointer"
					title="Open find bar (⌘F)"
					onclick={openFind}
				>
					{activeMatchIdx + 1}/{matchCount}
					{matchCount === 1 ? 'match' : 'matches'}
				</button>
				<button
					type="button"
					class="p-0.5 hover:text-gray-800 dark:hover:text-gray-200 cursor-pointer"
					title="Previous match"
					aria-label="Previous match"
					onclick={prevMatch}
				>
					<span class="i-lucide-chevron-up text-xs block"></span>
				</button>
				<button
					type="button"
					class="p-0.5 hover:text-gray-800 dark:hover:text-gray-200 cursor-pointer"
					title="Next match"
					aria-label="Next match"
					onclick={nextMatch}
				>
					<span class="i-lucide-chevron-down text-xs block"></span>
				</button>
				<button
					type="button"
					class="p-0.5 text-gray-400 hover:text-gray-600 dark:hover:text-gray-300 cursor-pointer"
					title="Clear highlights"
					aria-label="Clear highlights"
					onclick={clearFind}
				>
					<span class="i-lucide-x text-xs block"></span>
				</button>
			</div>
		{:else}
			<button
				type="button"
				class="btn-ghost btn-sm inline-flex items-center gap-1"
				title="Find in PDF (⌘F)"
				onclick={openFind}
			>
				<span class="i-lucide-search text-xs"></span>
				Find
			</button>
		{/if}

		{#if ondeletepages && pageCount > 1 && !removing}
			<button
				type="button"
				class="btn-ghost btn-sm inline-flex items-center gap-1"
				title="Remove blank or unwanted pages from this PDF"
				onclick={startRemoving}
			>
				<span class="i-lucide-file-minus text-xs"></span>
				Remove pages
			</button>
		{/if}

		<label class="inline-flex items-center gap-2 ml-auto"
			><span>{Math.round(zoom * 100)}%</span><input
				aria-label="Zoom PDF"
				type="range"
				min="0.75"
				max="2"
				step="0.25"
				value={zoom}
				onchange={(event) => setZoom(Number(event.currentTarget.value))}
			/></label
		>
		<button class="btn-ghost btn-sm" onclick={() => setZoom(1)}>Fit width</button>
		<a class="btn-ghost btn-sm no-underline" href={src} target="_blank" rel="noopener noreferrer"
			>Open PDF</a
		>
		{#if ondownload}<button class="btn-ghost btn-sm" onclick={ondownload}>Download PDF</button>{/if}
	</div>
	{#if removing}
		<div
			class="remove-bar flex flex-wrap items-center gap-x-3 gap-y-2 px-3 py-2 border-b border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/40 text-sm"
			role="region"
			aria-label="Remove pages"
		>
			<span class="text-red-900 dark:text-red-200" aria-live="polite">
				{#if marked.length === 0}
					Choose the pages to remove.
				{:else}
					{marked.length} of {pageCount} {pageCount === 1 ? 'page' : 'pages'} marked
				{/if}
			</span>
			{#if unmarkedBlank.length > 0}
				<button
					type="button"
					class="btn-ghost btn-sm text-red-800 dark:text-red-300 hover:bg-red-100 dark:hover:bg-red-900/40"
					onclick={() => (marked = [...marked, ...unmarkedBlank])}
				>
					Mark {unmarkedBlank.length} blank {unmarkedBlank.length === 1 ? 'page' : 'pages'}
				</button>
			{/if}
			{#if !keepsAPage}
				<span class="text-xs text-red-700 dark:text-red-300">Keep at least one page.</span>
			{/if}
			<div class="flex items-center gap-2 ml-auto">
				<button type="button" class="btn-ghost btn-sm" onclick={stopRemoving}>Cancel</button>
				<button
					type="button"
					class="btn-sm btn bg-red-600 text-white hover:bg-red-700 active:bg-red-800"
					disabled={marked.length === 0 || !keepsAPage}
					onclick={() => (confirmOpen = true)}
				>
					Remove {marked.length || ''}
					{marked.length === 1 ? 'page' : 'pages'}
				</button>
			</div>
		</div>
	{/if}
	{#if error}
		<div class="flex-1 flex items-center justify-center p-4 text-center">
			<span class="i-lucide-alert-circle text-red-400 mr-2"></span><span
				class="text-gray-600 dark:text-gray-400">{error}</span
			>
		</div>
	{:else}
		<div
			bind:this={viewport}
			class="flex-1 min-h-0 min-w-0 overflow-x-auto overflow-y-scroll overscroll-contain p-3"
			style="scrollbar-gutter: stable;"
		>
			{#if loading}
				<div class="flex items-center justify-center py-16">
					<span class="i-lucide-loader-2 animate-spin text-2xl text-gray-400"></span>
				</div>
			{/if}
			<div
				bind:this={canvasContainer}
				class="flex flex-col items-center gap-3"
				class:removing
			></div>
		</div>
	{/if}
</div>

<ConfirmDialog
	open={confirmOpen}
	title="Remove {marked.length === 1 ? 'page' : 'pages'} permanently?"
	message="{formatPageList(
		markedSorted,
	)} will be deleted from this PDF for good. No copy is kept, so this can't be undone."
	confirmLabel={deleting
		? 'Removing...'
		: `Remove ${marked.length} ${marked.length === 1 ? 'page' : 'pages'}`}
	onconfirm={confirmDelete}
	oncancel={() => !deleting && (confirmOpen = false)}
/>

<style>
	/* --- Remove-pages mode ------------------------------------------------ */
	:global(.pdf-page .page-overlay) {
		display: none;
	}
	.removing :global(.pdf-page .page-overlay) {
		display: block;
	}
	:global(.pdf-page canvas) {
		transition: opacity 180ms ease-out;
	}
	.removing :global(.pdf-page[data-marked]) {
		outline: 2px solid #dc2626;
		outline-offset: 2px;
		/* Hatched tint so even a blank white page reads as "going away" */
		background:
			repeating-linear-gradient(-45deg, rgb(220 38 38 / 0.08) 0 10px, transparent 10px 20px),
			#fef2f2;
	}
	.removing :global(.pdf-page[data-marked] canvas) {
		opacity: 0.25;
	}
	:global(.page-controls) {
		position: absolute;
		top: 0.5rem;
		right: 0.5rem;
		left: 0.5rem;
		z-index: 2;
		display: flex;
		align-items: center;
		justify-content: flex-end;
		gap: 0.5rem;
	}
	:global(.page-blank-chip) {
		display: none;
		margin-right: auto;
		padding: 0.125rem 0.5rem;
		border-radius: 9999px;
		font-size: 0.75rem;
		font-weight: 600;
		color: #92400e;
		background: #fef3c7;
		border: 1px solid #fcd34d;
	}
	:global(.pdf-page[data-blank] .page-blank-chip) {
		display: inline-block;
	}
	:global(.page-mark) {
		display: inline-flex;
		align-items: center;
		gap: 0.375rem;
		padding: 0.375rem 0.75rem;
		border-radius: 0.5rem;
		font-size: 0.8125rem;
		font-weight: 600;
		cursor: pointer;
		color: #b91c1c;
		background: #fff;
		border: 1px solid #fca5a5;
		box-shadow: 0 1px 3px rgb(15 23 42 / 0.12);
	}
	:global(.page-mark:hover) {
		background: #fef2f2;
	}
	:global(.page-mark[aria-pressed='true']) {
		color: #fff;
		background: #2a3648;
		border-color: #2a3648;
	}
	:global(.page-mark[aria-pressed='true'] .page-mark-icon) {
		display: none;
	}
	:global(.page-veil) {
		position: absolute;
		inset: 0;
		z-index: 1;
		display: flex;
		align-items: flex-start;
		justify-content: center;
		padding-top: 3.25rem;
		gap: 0.5rem;
		font-size: 0.9375rem;
		font-weight: 600;
		color: #b91c1c;
		opacity: 0;
		pointer-events: none;
		transition: opacity 180ms ease-out;
	}
	:global(.pdf-page[data-marked] .page-veil) {
		opacity: 1;
	}

	:global(.pdf-page) {
		position: relative;
		background: white;
	}
	:global(.pdf-page canvas) {
		display: block;
	}
	:global(.textLayer) {
		position: absolute;
		inset: 0;
		overflow: hidden;
		line-height: 1;
	}
	:global(.textLayer span) {
		color: transparent;
		position: absolute;
		white-space: pre;
		transform-origin: 0% 0%;
	}
	:global(.textLayer .highlight) {
		background-color: rgba(250, 204, 21, 0.45);
		border-radius: 2px;
	}
	:global(.textLayer .highlight.highlight-active) {
		background-color: rgba(249, 115, 22, 0.65);
		outline: 2px solid rgba(234, 88, 12, 0.9);
		border-radius: 2px;
	}
</style>
