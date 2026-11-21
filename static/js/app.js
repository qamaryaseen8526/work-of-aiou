document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('form[onsubmit]').forEach(form => {
    form.addEventListener('submit', e => {
      const attr = form.getAttribute('onsubmit');
      if (attr && attr.includes('confirm(')) {
        // Native inline confirmation is retained.
      }
    });
  });
});
