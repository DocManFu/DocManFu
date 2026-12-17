<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/stores';
	import { goto } from '$app/navigation';
	import { listBills } from '$lib/api/bills.js';
	import { theme } from '$lib/stores/theme.js';
	import { auth, currentUser, isAdmin } from '$lib/stores/auth.js';
	import { commandPaletteOpen } from '$lib/stores/search.js';
	import { pop, swap } from '$lib/utils/motion.js';

	const navLinks = [
		{ href: '/documents', label: 'Documents', icon: 'i-lucide-files' },
		{ href: '/bills', label: 'Bills', icon: 'i-lucide-receipt' },
		{ href: '/upload', label: 'Upload', icon: 'i-lucide-upload' },
		{ href: '/search', label: 'Search', icon: 'i-lucide-search' },
		{ href: '/jobs', label: 'Jobs', icon: 'i-lucide-activity' },
		{ href: '/tags', label: 'Tags', icon: 'i-lucide-tags' },
	];

	function isActive(href: string, pathname: string): boolean {
		return pathname.startsWith(href);
	}

	let unpaidBillCount = $state(0);

	async function refreshUnpaidBillCount() {
		try {
			unpaidBillCount = (await listBills('unpaid', 0, 1)).total;
		} catch {
			// The navbar should remain usable if the count request fails.
		}
	}

	onMount(() => {
		refreshUnpaidBillCount();
		window.addEventListener('docmanfu:bills-updated', refreshUnpaidBillCount);
		return () => window.removeEventListener('docmanfu:bills-updated', refreshUnpaidBillCount);
	});

	function handleLogout() {
		auth.logout();
		goto('/auth/login');
	}
</script>

<nav
	class="bg-white border-b border-gray-200 sticky top-0 z-40 dark:bg-gray-900 dark:border-gray-700"
>
	<div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
		<div class="flex items-center justify-between h-16">
			<a
				href="/documents"
				class="flex items-center gap-2 text-lg font-bold text-brand-600 no-underline"
			>
				<img src="/logo.png" alt="DocManFu" class="w-8 h-8 rounded-lg" />
				<span class="hidden sm:inline">DocManFu</span>
			</a>

			<div class="flex items-center gap-0.5 sm:gap-1">
				{#each navLinks as link}
					<a
						href={link.href}
						class="press flex items-center gap-2 px-1.5 sm:px-3 py-2 rounded-lg text-sm font-medium no-underline
							{isActive(link.href, $page.url.pathname)
							? 'bg-brand-50 text-brand-700 dark:bg-brand-900/30 dark:text-brand-400'
							: 'text-gray-600 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-400 dark:hover:bg-gray-800 dark:hover:text-gray-200'}"
					>
						<span class={link.icon}></span>
						<span class="hidden sm:inline">{link.label}</span>
						{#if link.href === '/bills'}
							<span
								class="inline-flex min-w-5 h-5 items-center justify-center rounded-full bg-amber-100 px-1 text-xs font-semibold text-amber-800 dark:bg-amber-900/40 dark:text-amber-300"
								aria-label={`${unpaidBillCount} unpaid bills`}
							>
								<!-- The count springs when it changes, e.g. after marking a bill paid -->
								{#key unpaidBillCount}
									<span class="inline-block" in:pop={{ scale: 0.6, duration: 420 }}
										>{unpaidBillCount}</span
									>
								{/key}
							</span>
						{/if}
					</a>
				{/each}

				{#if $isAdmin}
					<a
						href="/admin/users"
						class="press flex items-center gap-2 px-1.5 sm:px-3 py-2 rounded-lg text-sm font-medium no-underline
							{isActive('/admin', $page.url.pathname)
							? 'bg-brand-50 text-brand-700 dark:bg-brand-900/30 dark:text-brand-400'
							: 'text-gray-600 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-400 dark:hover:bg-gray-800 dark:hover:text-gray-200'}"
						title="Admin"
					>
						<span class="i-lucide-shield"></span>
						<span class="hidden sm:inline">Admin</span>
					</a>
				{/if}

				<!-- Global quick search trigger (Command Palette, works on mobile & desktop) -->
				<button
					id="global-search"
					type="button"
					class="ml-1 sm:ml-2 flex items-center gap-2 px-2.5 py-1.5 border border-gray-300 dark:border-gray-600 rounded-lg text-sm text-gray-500 dark:text-gray-400 hover:border-brand-400 hover:text-gray-700 dark:hover:text-gray-200 bg-white dark:bg-gray-800 cursor-pointer press"
					title="Quick search (⌘K or /)"
					aria-label="Open quick search"
					onclick={() => commandPaletteOpen.open()}
				>
					<span class="i-lucide-search text-sm"></span>
					<span class="hidden md:inline text-xs">Search…</span>
					<kbd
						class="hidden md:inline text-[10px] font-mono px-1.5 py-0.5 rounded bg-gray-100 dark:bg-gray-700 text-gray-500 dark:text-gray-300 border border-gray-200 dark:border-gray-600"
						>⌘K</kbd
					>
				</button>

				<!-- Dark mode toggle -->
				<button class="btn-icon ml-1" title="Toggle dark mode" onclick={() => theme.toggle()}>
					{#key $theme}
						<span class="block {$theme === 'dark' ? 'i-lucide-sun' : 'i-lucide-moon'}" in:swap
						></span>
					{/key}
				</button>

				<!-- User menu -->
				{#if $currentUser}
					<div
						class="flex items-center gap-2 ml-2 pl-2 border-l border-gray-200 dark:border-gray-700"
					>
						<a
							href="/profile"
							class="text-sm text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-200 hidden sm:inline no-underline"
							title="Profile"
						>
							{$currentUser.username}
						</a>
						<button class="btn-icon" title="Sign out" onclick={handleLogout}>
							<span class="i-lucide-log-out"></span>
						</button>
					</div>
				{/if}
			</div>
		</div>
	</div>
</nav>
