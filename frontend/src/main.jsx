import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';

function initButtonCursorInteractions() {
  if (typeof window === 'undefined' || typeof document === 'undefined') return;
  const finePointer = window.matchMedia?.('(pointer: fine)')?.matches;
  const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
  if (!finePointer || reducedMotion) return;

  let activeButton = null;

  const resetButton = (btn) => {
    if (!btn) return;
    btn.style.removeProperty('--mx');
    btn.style.removeProperty('--my');
    btn.style.removeProperty('--tx');
    btn.style.removeProperty('--ty');
    btn.classList.remove('btn-cursor-active');
  };

  document.addEventListener(
    'pointermove',
    (event) => {
      const target =
        event.target instanceof Element
          ? event.target.closest('button:not(:disabled)')
          : null;

      if (activeButton && activeButton !== target) {
        resetButton(activeButton);
        activeButton = null;
      }

      if (!target) return;
      activeButton = target;

      const rect = target.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;

      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      const normX = (x / rect.width - 0.5) * 2; // -1 to 1
      const normY = (y / rect.height - 0.5) * 2; // -1 to 1

      // Subtle cursor-following spotlight coordinates + gentle magnetic pull (max 2px)
      target.style.setProperty('--mx', `${x.toFixed(1)}px`);
      target.style.setProperty('--my', `${y.toFixed(1)}px`);
      target.style.setProperty('--tx', `${(normX * 2).toFixed(2)}px`);
      target.style.setProperty('--ty', `${(normY * 1.5).toFixed(2)}px`);
      target.classList.add('btn-cursor-active');
    },
    { passive: true }
  );

  document.addEventListener(
    'pointerdown',
    () => {
      if (activeButton) {
        activeButton.style.setProperty('--tx', '0px');
        activeButton.style.setProperty('--ty', '0px');
      }
    },
    { passive: true }
  );

  window.addEventListener('blur', () => {
    if (activeButton) {
      resetButton(activeButton);
      activeButton = null;
    }
  });
}

initButtonCursorInteractions();

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <App />
  </StrictMode>
);
