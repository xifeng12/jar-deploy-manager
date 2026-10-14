import { useEffect, useId, useRef } from 'react';

export function Modal({ title, icon, children, footer, onClose }) {
  const dialogRef = useRef(null);
  const titleId = useId();
  useEffect(() => {
    const previous = document.activeElement;
    dialogRef.current?.querySelector('button, input, select, textarea')?.focus();
    return () => previous?.focus();
  }, []);

  useEffect(() => {
    document.addEventListener('keydown', handleKey);
    return () => document.removeEventListener('keydown', handleKey);
  }, [onClose]);

  function handleKey(event) {
    if (event.key === 'Escape') {
      event.stopPropagation();
      onClose();
    }
    if (event.key !== 'Tab') return;
    const items = Array.from(dialogRef.current.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex="0"]'));
    const first = items[0];
    const last = items[items.length - 1];
    if (!dialogRef.current.contains(document.activeElement)) {
      event.preventDefault();
      first?.focus();
    } else if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last?.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first?.focus();
    }
  }

  return (
    <div className="react-modal-backdrop" role="dialog" aria-modal="true" aria-labelledby={titleId} ref={dialogRef}>
      <div className="modal-dialog modal-lg react-modal">
        <div className="modal-content">
          <div className="modal-header">
            <h5 className="modal-title" id={titleId}><i className={`bi ${icon} me-2`} aria-hidden="true" />{title}</h5>
            <button type="button" className="btn-close" aria-label="关闭弹窗" onClick={onClose} />
          </div>
          <div className="modal-body">{children}</div>
          <div className="modal-footer">{footer}</div>
        </div>
      </div>
    </div>
  );
}

export function Empty({ icon, text }) {
  return <div className="empty-state"><i className={`bi ${icon}`} aria-hidden="true" /><p>{text}</p></div>;
}
