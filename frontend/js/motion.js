/* 食光机 · 首屏揭示与弹窗动效 */
(function (window) {
    'use strict';
    const reducedQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
    const focusableSelector = 'button:not(:disabled), a[href], input:not(:disabled):not([type="hidden"]), select:not(:disabled), textarea:not(:disabled), [tabindex="0"]';
    const dialogs = [];
    let observer;
    let previousOverflow;

    function show(element) {
        observer?.unobserve(element);
        element.classList.remove('motion-pending');
        element.classList.add('is-visible');
    }

    function reveal(root = document) {
        if (reducedQuery.matches || !('IntersectionObserver' in window)) return;
        observer ||= new IntersectionObserver(entries => {
            entries.forEach(entry => {
                if (entry.isIntersecting) show(entry.target);
            });
        }, { threshold: 0 });

        root.querySelectorAll('.motion-reveal:not(.is-visible)').forEach(element => {
            element.classList.add('motion-pending');
            observer.observe(element);
        });
    }

    document.addEventListener('focusin', event => {
        const section = event.target.closest('.motion-pending');
        if (section) show(section);
    });
    reducedQuery.addEventListener('change', event => {
        if (event.matches) {
            document.querySelectorAll('.motion-pending').forEach(show);
            document.querySelectorAll('.motion-results').forEach(element => {
                element.getAnimations?.().forEach(animation => animation.cancel());
            });
        }
    });

    function refreshResults(element) {
        if (!element || reducedQuery.matches || !element.animate) return;
        element.getAnimations().forEach(animation => animation.cancel());
        element.animate([{ opacity: 0.68 }, { opacity: 1 }], {
            duration: 160, easing: 'ease-out'
        });
    }

    function canFocus(element) {
        return !!(element?.isConnected && element.getClientRects().length &&
            !element.closest('[inert]') && getComputedStyle(element).visibility === 'visible');
    }

    function focusDialog(entry) {
        const preferred = typeof entry.focus === 'string' ? entry.dialog.querySelector(entry.focus) : entry.focus;
        const fallback = Array.from(entry.dialog.querySelectorAll(focusableSelector)).find(canFocus);
        const target = canFocus(preferred) ? preferred : fallback || entry.dialog;
        target.focus({ preventScroll: true });
        if (entry.selectText && target === preferred) target.select?.();
    }

    function setDialogState(overlay, open, options = {}) {
        if (!overlay) return;
        const index = dialogs.findIndex(entry => entry.overlay === overlay);
        if (!open) {
            if (index === -1) return;
            const wasTop = index === dialogs.length - 1;
            const [entry] = dialogs.splice(index, 1);
            overlay.classList.remove('active');
            overlay.inert = true;
            const underlying = dialogs.at(-1);
            if (wasTop && underlying) underlying.overlay.inert = false;
            if (!dialogs.length) document.body.style.overflow = previousOverflow;
            if (wasTop) {
                if (canFocus(entry.trigger)) entry.trigger.focus({ preventScroll: true });
                else if (underlying) focusDialog(underlying);
            }
            return;
        }

        if (index !== -1) return;
        const dialog = overlay.querySelector('[role="dialog"], .modal, .app-dialog-box');
        if (!dialog) return;
        dialog.setAttribute('role', 'dialog');
        dialog.setAttribute('aria-modal', 'true');
        dialog.tabIndex = -1;
        const title = dialog.querySelector('.modal-title, .app-dialog-title, h1, h2, h3');
        if (title) {
            if (!title.id) title.id = `${overlay.id || 'dialog'}-title`;
            dialog.setAttribute('aria-labelledby', title.id);
        }
        if (!dialogs.length) {
            previousOverflow = document.body.style.overflow;
            document.body.style.overflow = 'hidden';
        } else {
            dialogs.at(-1).overlay.inert = true;
        }
        const entry = { overlay, dialog, trigger: document.activeElement, ...options };
        dialogs.push(entry);
        overlay.classList.add('motion-overlay');
        // Resolve the closed pose before the first transition from display: none.
        overlay.getBoundingClientRect();
        overlay.inert = false;
        overlay.classList.add('active');
        if (!overlay.dataset.motionBackdrop) {
            overlay.dataset.motionBackdrop = 'true';
            overlay.addEventListener('click', event => {
                const current = dialogs.at(-1);
                if (event.target === overlay && current?.overlay === overlay) current.dismiss?.();
            });
        }
        requestAnimationFrame(() => {
            if (dialogs.at(-1) === entry) focusDialog(entry);
        });
    }

    document.addEventListener('keydown', event => {
        const entry = dialogs.at(-1);
        if (!entry || event.defaultPrevented) return;
        if (event.key === 'Escape' && entry.dismiss) {
            event.preventDefault();
            event.stopImmediatePropagation();
            entry.dismiss();
        }
        if (event.key !== 'Tab') return;
        const controls = Array.from(entry.dialog.querySelectorAll(focusableSelector)).filter(canFocus);
        const first = controls[0];
        const last = controls.at(-1);
        const focused = document.activeElement;
        if (!first || !controls.includes(focused) || (event.shiftKey ? focused === first : focused === last)) {
            event.preventDefault();
            (event.shiftKey ? last || entry.dialog : first || entry.dialog).focus();
        }
    }, true);

    if (typeof window.confetti === 'function') {
        const celebrate = window.confetti;
        window.confetti = function (...args) {
            return reducedQuery.matches ? Promise.resolve(null) : celebrate.apply(this, args);
        };
    }

    window.AppMotion = {
        reveal,
        refreshResults,
        setDialogState,
        get reduced() { return reducedQuery.matches; }
    };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => reveal());
    else reveal();
})(window);
