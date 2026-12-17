<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/stores';
	import { goto, onNavigate } from '$app/navigation';
	import '../app.css';
	import 'virtual:uno.css';
	import Navbar from '$lib/components/layout/Navbar.svelte';
	import ToastContainer from '$lib/components/shared/ToastContainer.svelte';
	import JobTracker from '$lib/components/jobs/JobTracker.svelte';
	import KeyboardShortcuts from '$lib/components/shared/KeyboardShortcuts.svelte';
	import ShortcutsHelp from '$lib/components/shared/ShortcutsHelp.svelte';
	import CommandPalette from '$lib/components/shared/CommandPalette.svelte';
	import { jobStore } from '$lib/stores/jobs.js';
	import { auth, isAuthenticated } from '$lib/stores/auth.js';
	import type { Snippet } from 'svelte';

	let { children }: { children: Snippet } = $props();

	let ready = $state(false);

	onMount(() => {
		auth.loadFromStorage();
		ready = true;
	});

	// Auth guard: redirect to login if not authenticated (except auth routes)
	$effect(() => {
		if (!ready) return;
		const path = $page.url.pathname;
		const isAuthRoute = path.startsWith('/auth');
		const authenticated = $isAuthenticated;

		if (!authenticated && !isAuthRoute) {
			goto('/auth/login');
		}
	});

	// Crossfade between pages with the View Transitions API. Same-path navigations
	// (search and filter query updates while typing) are left alone so they stay instant.
	onNavigate((navigation) => {
		if (!document.startViewTransition) return;
		if (navigation.from?.url.pathname === navigation.to?.url.pathname) return;
		return new Promise((resolve) => {
			document.startViewTransition(async () => {
				resolve();
				await navigation.complete;
			});
		});
	});

	// Init job store only when authenticated
	let jobStoreActive = false;
	$effect(() => {
		if ($isAuthenticated && !jobStoreActive) {
			jobStore.init();
			jobStoreActive = true;
		} else if (!$isAuthenticated && jobStoreActive) {
			jobStore.destroy();
			jobStoreActive = false;
		}
	});
</script>

{#if !ready}
	<div class="min-h-screen flex items-center justify-center">
		<div class="i-lucide-loader-2 animate-spin text-2xl text-gray-400"></div>
	</div>
{:else if $page.url.pathname.startsWith('/auth')}
	{@render children()}
	<ToastContainer />
{:else if $isAuthenticated}
	<KeyboardShortcuts />
	<div class="min-h-screen flex flex-col">
		<Navbar />
		<main class="flex-1">
			{@render children()}
		</main>
		<ToastContainer />
		<JobTracker />
		<ShortcutsHelp />
		<CommandPalette />
	</div>
{/if}
