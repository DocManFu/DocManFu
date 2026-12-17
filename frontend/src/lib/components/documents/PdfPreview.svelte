<script lang="ts">
	import { onMount, tick } from 'svelte';
	import { get } from 'svelte/store';
	import * as pdfjsLib from 'pdfjs-dist';
	import { TextLayer } from 'pdfjs-dist';
	import pdfjsWorker from 'pdfjs-dist/build/pdf.worker.min.mjs?url';
	import { auth } from '$lib/stores/auth.js';

	pdfjsLib.GlobalWorkerOptions.workerSrc = pdfjsWorker;

	interface Props {
		src: string;
		highlight?: string;
		initialPage?: number | null;
		ondownload?: () => void;
	}
	let { src, highlight = '', initialPage = null, ondownload }: Props = $props();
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

	let pdf: pdfjsLib.PDFDocumentProxy | undefined;
	let resizeObserver: ResizeObserver | undefined;
	let renderVersion = 0;
	let lastRenderedWidth = 0;
	let activeRenderWidth = 0;
	let renderTimer: ReturnType<typeof setTimeout> | undefined;
	let matchEls: HTMLElement[] = [];
	let scrolledInitially = false;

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
			canvasContainer.appendChild(pageDiv);
			const context = canvas.getContext('2d')!;
			context.scale(dpr, dpr);
			await page.render({ canvas, canvasContext: context, viewport: pageViewport }).promise;
			if (version !== renderVersion) return;
			await new TextLayer({
				textContentSource: await page.getTextContent(),
				container: layer,
				viewport: pageViewport,
			}).render();
			if (version !== renderVersion) return;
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
			<div bind:this={canvasContainer} class="flex flex-col items-center gap-3"></div>
		</div>
	{/if}
</div>

<style>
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
