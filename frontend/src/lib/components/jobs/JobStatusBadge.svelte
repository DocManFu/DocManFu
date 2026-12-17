<script lang="ts">
	import { pop } from '$lib/utils/motion.js';

	interface Props {
		status: 'pending' | 'processing' | 'completed' | 'failed';
	}

	let { status }: Props = $props();

	const styles: Record<string, string> = {
		pending: 'bg-yellow-100 text-yellow-800',
		processing: 'bg-blue-100 text-blue-800',
		completed: 'bg-green-100 text-green-800',
		failed: 'bg-red-100 text-red-800',
	};

	const icons: Record<string, string> = {
		pending: 'i-lucide-clock',
		processing: 'i-lucide-loader-2 animate-spin',
		completed: 'i-lucide-check-circle',
		failed: 'i-lucide-x-circle',
	};
</script>

<span class="badge transition-colors duration-200 ease-out {styles[status]}">
	<!-- Keyed so the icon springs in only when the status changes, not on first render -->
	{#key status}
		<span class="inline-flex mr-1" in:pop={{ scale: 0.5, duration: 420 }}>
			<span class="{icons[status]} text-xs"></span>
		</span>
	{/key}
	{status}
</span>
