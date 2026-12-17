/**
 * Light-dismiss fallback for native `<dialog closedby="any">` on browsers
 * (like Safari) that don't yet support the `closedby` attribute.
 */
export function lightDismiss(dialog: HTMLDialogElement) {
	if ('closedBy' in HTMLDialogElement.prototype) return {};

	const isOutside = (e: PointerEvent) => {
		const r = dialog.getBoundingClientRect();
		return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
	};

	let pressedOutside = false;
	const onDown = (e: PointerEvent) => {
		pressedOutside = isOutside(e);
	};
	const onUp = (e: PointerEvent) => {
		if (pressedOutside && isOutside(e)) dialog.close();
	};

	dialog.addEventListener('pointerdown', onDown);
	dialog.addEventListener('pointerup', onUp);

	return {
		destroy() {
			dialog.removeEventListener('pointerdown', onDown);
			dialog.removeEventListener('pointerup', onUp);
		},
	};
}
