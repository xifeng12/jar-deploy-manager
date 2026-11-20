import { createContext, useContext, useId, useLayoutEffect, useRef } from 'react';

export const ToastContext = createContext([]);

const timePattern = '(?:[01]?[0-9]|2[0-3]):[0-5][0-9]';
const timeFormat = new RegExp(`^${timePattern}$`);

export function normalizeScheduleTime(value) {
  return timeFormat.test(value) ? value.padStart(5, '0') : '';
}

export function ScheduleTimeInput(props) {
  return <input type="text" name="time" placeholder="09:30" pattern={timePattern} title="请输入 24 小时制时间，例如 09:30" required {...props} />;
}

export function ToastStack() {
  const toasts = useContext(ToastContext);
  return (
    <div className="toast-stack" role="status" aria-atomic="false">
      {toasts.map((item) => <div className={`react-toast toast-${item.type}`} key={item.id}>{item.message}</div>)}
    </div>
  );
}

export function Modal({ title, icon, children, footer, onClose }) {
  const dialogRef = useRef(null);
  const titleId = useId();
  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    dialog.querySelector('[data-initial-focus]')?.setAttribute('autofocus', '');
    dialog.showModal();
    return () => dialog.close();
  }, []);

  return (
    <dialog className="react-modal" aria-labelledby={titleId} ref={dialogRef} onClose={(event) => {
      if (!event.currentTarget.open) onClose();
    }}>
      <div className="modal-content">
        <div className="modal-header">
          <h2 className="modal-title h5" id={titleId}><i className={`bi ${icon} me-2`} aria-hidden="true" />{title}</h2>
          <button type="button" className="btn-close" aria-label="关闭弹窗" onClick={() => dialogRef.current.close()} />
        </div>
        <div className="modal-body">{children}</div>
        <div className="modal-footer">{footer}</div>
      </div>
      <ToastStack />
    </dialog>
  );
}

export function Empty({ icon, text }) {
  return <div className="empty-state"><i className={`bi ${icon}`} aria-hidden="true" /><p>{text}</p></div>;
}
