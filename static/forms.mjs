// Shared form submission behavior, adapted from SysDesPro without its jQuery stack.
export function bindForm(form, { submit, clearError, onError }) {
  let submitting = false;
  form.addEventListener("invalid", () => form.classList.add("was-validated"), true);
  const listener = async (event) => {
    event.preventDefault();
    if (submitting) return;
    if (!form.reportValidity()) {
      form.classList.add("was-validated");
      return;
    }
    submitting = true;
    const controls = [...form.querySelectorAll('[type="submit"]')];
    const disabled = controls.map((control) => control.disabled);
    const previousBusy = form.getAttribute("aria-busy");
    controls.forEach((control) => { control.disabled = true; });
    form.setAttribute("aria-busy", "true");
    try {
      clearError?.();
      await submit();
    } catch (error) {
      if (onError) await onError(error);
      else throw error;
    } finally {
      controls.forEach((control, index) => { control.disabled = disabled[index]; });
      if (previousBusy === null) form.removeAttribute("aria-busy");
      else form.setAttribute("aria-busy", previousBusy);
      submitting = false;
    }
  };
  form.addEventListener("submit", listener);
  return listener;
}
