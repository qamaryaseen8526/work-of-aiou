document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('form[onsubmit]').forEach(form => {
    form.addEventListener('submit', e => {
      const attr = form.getAttribute('onsubmit');
      if (attr && attr.includes('confirm(')) {
        // Native inline confirmation is retained.
      }
    });
  });

  const timeoutMeta = document.querySelector('meta[name="session-timeout-ms"]');
  if (timeoutMeta) {
    const timeoutMs = Number(timeoutMeta.content);
    const csrfToken = document.querySelector('meta[name="session-csrf-token"]').content;
    const activityUrl = document.querySelector('meta[name="session-activity-url"]').content;
    const expiredUrl = document.querySelector('meta[name="session-expired-url"]').content;
    const loginUrl = document.querySelector('meta[name="session-login-url"]').content;
    const expiredLoginUrl = new URL(loginUrl, window.location.href);
    expiredLoginUrl.searchParams.set('expired', '1');
    let idleTimer;
    let activityPingTimer;
    let lastPingAt = 0;
    let activityPingInFlight = false;
    let activityPingQueued = false;
    let endingSession = false;

    const postSessionRequest = url => fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ _csrf: csrfToken }),
      credentials: 'same-origin',
      keepalive: true,
      redirect: 'manual',
    });

    const sendActivityPing = () => {
      if (endingSession) return;
      if (activityPingInFlight) {
        activityPingQueued = true;
        return;
      }
      lastPingAt = Date.now();
      activityPingInFlight = true;
      postSessionRequest(activityUrl).then(response => {
        if (!response.ok) {
          endingSession = true;
          window.location.replace(expiredLoginUrl.toString());
        }
      }).catch(error => {
        console.error('Could not refresh session activity.', error);
      }).finally(() => {
        activityPingInFlight = false;
        if (activityPingQueued && !endingSession) {
          activityPingQueued = false;
          sendActivityPing();
        }
      });
    };

    const expireSession = () => {
      if (endingSession) return;
      endingSession = true;
      let navigated = false;
      const navigateToLogin = () => {
        if (navigated) return;
        navigated = true;
        window.location.replace(expiredLoginUrl.toString());
      };
      const fallbackTimer = setTimeout(navigateToLogin, 1500);
      postSessionRequest(expiredUrl).finally(() => {
        clearTimeout(fallbackTimer);
        navigateToLogin();
      }).catch(error => {
        console.error('Could not complete the session-expiration request.', error);
      });
    };

    const registerActivity = () => {
      if (endingSession) return;
      clearTimeout(idleTimer);
      idleTimer = setTimeout(expireSession, timeoutMs);
      const waitForPing = 1000 - (Date.now() - lastPingAt);
      if (waitForPing <= 0) {
        clearTimeout(activityPingTimer);
        activityPingTimer = undefined;
        sendActivityPing();
      } else if (!activityPingTimer) {
        activityPingTimer = setTimeout(() => {
          activityPingTimer = undefined;
          sendActivityPing();
        }, waitForPing);
      }
    };

    ['mousemove', 'click', 'keydown', 'scroll', 'input', 'change', 'focusin', 'touchstart', 'pointerdown']
      .forEach(eventName => {
        document.addEventListener(eventName, registerActivity, { capture: true, passive: true });
      });
    idleTimer = setTimeout(expireSession, timeoutMs);
  }

  const initializeCaseSearch = search => {
    if (search.dataset.initialized) return;
    search.dataset.initialized = 'true';
    const input = search.querySelector('input[type="search"]');
    const selectedCase = search.querySelector('input[type="hidden"][name^="case_id"]');
    const results = search.querySelector('[role="listbox"]');
    const status = search.querySelector('[data-case-search-status]') ||
      search.parentElement.querySelector('#case-search-status');
    const endpoint = search.dataset.searchUrl;
    let debounceTimer;
    let controller;
    let currentQuery = '';
    let nextOffset = 0;
    let totalResults = 0;
    let activeIndex = -1;

    const setExpanded = expanded => {
      results.hidden = !expanded;
      input.setAttribute('aria-expanded', String(expanded));
      if (!expanded) input.removeAttribute('aria-activedescendant');
    };

    const makeOption = item => {
      const option = document.createElement('button');
      option.type = 'button';
      option.className = 'case-search-result';
      option.id = `${input.id}-option-${item.case_id}`;
      option.setAttribute('role', 'option');
      option.setAttribute('aria-selected', 'false');

      const title = document.createElement('strong');
      title.textContent = `Case #${item.case_id} — ${item.name}`;
      const details = document.createElement('small');
      details.textContent = [
        item.roll_number && `Roll: ${item.roll_number}`,
        item.reg_number && `Reg: ${item.reg_number}`,
        item.program,
        item.department,
      ].filter(Boolean).join(' · ');
      option.append(title, details);
      option.addEventListener('click', () => {
        selectedCase.value = item.case_id;
        input.value = [
          `Case #${item.case_id}`,
          item.name,
          item.roll_number,
          item.reg_number,
          item.program,
          item.department,
        ].filter(Boolean).join(' · ');
        if (status) status.textContent = `Selected Case #${item.case_id} for ${item.name}.`;
        setExpanded(false);
      });
      return option;
    };

    const updateActiveOption = options => {
      options.forEach((option, index) => {
        const active = index === activeIndex;
        option.classList.toggle('active', active);
        option.setAttribute('aria-selected', String(active));
      });
      if (options[activeIndex]) {
        input.setAttribute('aria-activedescendant', options[activeIndex].id);
        options[activeIndex].scrollIntoView({ block: 'nearest' });
      } else {
        input.removeAttribute('aria-activedescendant');
      }
    };

    const searchCases = async (query, offset = 0) => {
      if (controller) controller.abort();
      controller = new AbortController();
      const requestController = controller;
      if (offset === 0) {
        results.replaceChildren();
        activeIndex = -1;
        if (status) status.textContent = 'Searching cases...';
      } else {
        const moreButton = results.querySelector('.case-search-more');
        if (moreButton) moreButton.remove();
        if (status) status.textContent =
          `Loading more cases (${Math.min(offset, totalResults)} of ${totalResults})...`;
      }
      setExpanded(true);
      const params = new URLSearchParams({ q: query, offset: String(offset) });

      try {
        const response = await fetch(`${endpoint}?${params}`, {
          headers: { Accept: 'application/json' },
          signal: requestController.signal,
        });
        if (!response.ok) throw new Error(`Search failed (${response.status}).`);
        const data = await response.json();
        if (requestController !== controller || query !== input.value.trim()) return;

        if (offset === 0) results.replaceChildren();
        if (data.total === 0) {
          const empty = document.createElement('div');
          empty.className = 'case-search-empty';
          empty.textContent = 'No matching student or case found';
          results.append(empty);
          if (status) status.textContent = empty.textContent;
          nextOffset = 0;
          totalResults = 0;
          return;
        }

        data.results.forEach(item => results.append(makeOption(item)));
        nextOffset = data.offset + data.results.length;
        totalResults = data.total;
        const shown = Math.min(nextOffset, totalResults);
        if (status) status.textContent = `Showing ${shown} of ${totalResults} matching cases.`;

        if (data.has_more) {
          const more = document.createElement('button');
          more.type = 'button';
          more.className = 'case-search-more';
          more.textContent = 'Load more matching cases';
          more.addEventListener('click', () => searchCases(currentQuery, nextOffset));
          results.append(more);
        }
      } catch (error) {
        if (error.name === 'AbortError' || requestController !== controller) return;
        const message = document.createElement('div');
        message.className = 'case-search-empty';
        message.textContent = 'Could not search cases. Please try again.';
        results.replaceChildren(message);
        if (status) status.textContent = message.textContent;
        setExpanded(true);
      }
    };

    input.addEventListener('input', () => {
      selectedCase.value = '';
      currentQuery = input.value.trim();
      clearTimeout(debounceTimer);
      if (!currentQuery) {
        if (controller) controller.abort();
        results.replaceChildren();
        setExpanded(false);
        if (status) status.textContent = 'Type at least one character to search student cases.';
        return;
      }
      if (controller) controller.abort();
      results.replaceChildren();
      setExpanded(true);
      if (status) status.textContent = 'Searching cases...';
      debounceTimer = setTimeout(() => searchCases(currentQuery), 120);
    });

    input.addEventListener('keydown', event => {
      const options = [...results.querySelectorAll('.case-search-result')];
      if (event.key === 'ArrowDown' && options.length) {
        event.preventDefault();
        activeIndex = Math.min(activeIndex + 1, options.length - 1);
        updateActiveOption(options);
      } else if (event.key === 'ArrowUp' && options.length) {
        event.preventDefault();
        activeIndex = Math.max(activeIndex - 1, 0);
        updateActiveOption(options);
      } else if (event.key === 'Enter' && !results.hidden) {
        const option = options[activeIndex] || options[0];
        if (option) {
          event.preventDefault();
          option.click();
        }
      } else if (event.key === 'Escape') {
        setExpanded(false);
      }
    });

    document.addEventListener('click', event => {
      if (!search.contains(event.target)) setExpanded(false);
    });
  };

  document.querySelectorAll('[data-case-search]').forEach(initializeCaseSearch);
  document.querySelectorAll('form').forEach(form => {
    if (!form.querySelector('[data-case-search]')) return;
    form.addEventListener('submit', event => {
      const activeRows = [...form.querySelectorAll('[data-allocation-row]')].filter(row => (
        row.querySelector('input[type="search"]').value.trim() ||
        row.querySelector('input[type="hidden"][name^="case_id"]').value ||
        row.querySelector('[name="allocation_amount[]"]').value.trim() ||
        row.querySelector('[name="allocation_description[]"]').value.trim() ||
        row.querySelector('[name="allocation_purpose[]"]').value ||
        row.querySelector('[name="allocation_department[]"]').value
      ));
      const incompleteDepartment = activeRows.find(row =>
        !row.querySelector('[name="allocation_department[]"]').value
      );
      if (incompleteDepartment) {
        event.preventDefault();
        const select = incompleteDepartment.querySelector('[name="allocation_department[]"]');
        const status = incompleteDepartment.querySelector('[data-department-status]');
        if (status) status.textContent = 'Select a department for this allocation.';
        select.focus();
        return;
      }
      const incompletePurpose = activeRows.find(row =>
        !row.querySelector('[name="allocation_purpose[]"]').value
      );
      if (incompletePurpose) {
        event.preventDefault();
        const select = incompletePurpose.querySelector('[name="allocation_purpose[]"]');
        const status = incompletePurpose.querySelector('[data-purpose-status]');
        if (status) status.textContent = 'Select a purpose for this allocation.';
        select.focus();
        return;
      }
      const incomplete = [...form.querySelectorAll('[data-case-search]')].find(search => {
        const input = search.querySelector('input[type="search"]');
        const selectedCase = search.querySelector('input[type="hidden"][name^="case_id"]');
        const row = search.closest('[data-allocation-row]');
        const rowHasInput = row && (
          input.value.trim() ||
          row.querySelector('[name="allocation_amount[]"]').value.trim() ||
          row.querySelector('[name="allocation_description[]"]').value.trim() ||
          row.querySelector('[name="allocation_purpose[]"]').value ||
          row.querySelector('[name="allocation_department[]"]').value
        );
        return (!row || rowHasInput) && !selectedCase.value;
      });
      if (incomplete) {
        event.preventDefault();
        const input = incomplete.querySelector('input[type="search"]');
        const status = incomplete.querySelector('[data-case-search-status]') ||
          incomplete.parentElement.querySelector('#case-search-status');
        if (status) status.textContent = 'Select a case from the search results before saving.';
        input.focus();
      }
    });
    form.addEventListener('change', event => {
      const statusSelector = event.target.matches('[name="allocation_department[]"]')
        ? '[data-department-status]'
        : event.target.matches('[name="allocation_purpose[]"]')
          ? '[data-purpose-status]'
          : '';
      if (!statusSelector) return;
      const status = event.target.closest('[data-allocation-row]').querySelector(statusSelector);
      if (status) status.textContent = '';
    });
  });

  document.querySelectorAll('[data-bulk-calculator]').forEach(calculator => {
    const list = calculator.querySelector('[data-allocation-list]');
    const template = calculator.querySelector('[data-allocation-template]');
    const addButton = calculator.querySelector('[data-add-allocation]');
    let rowIndex = list.querySelectorAll('[data-allocation-row]').length;

    const cents = value => {
      const number = Number(value);
      return Number.isFinite(number) ? Math.round(number * 100) : 0;
    };
    const format = value => `Rs. ${(value / 100).toFixed(2)}`;
    const update = () => {
      const receivedInput = calculator.querySelector('[name="amount_received"]');
      const available = receivedInput
        ? cents(receivedInput.value)
        : cents(calculator.dataset.availableAmount);
      const distributed = [...calculator.querySelectorAll('[name="allocation_amount[]"]')]
        .reduce((sum, input) => sum + cents(input.value), 0);
      calculator.querySelector('[data-calc-total]').textContent = format(available);
      calculator.querySelector('[data-calc-distributed]').textContent = format(distributed);
      const remaining = calculator.querySelector('[data-calc-remaining]');
      remaining.textContent = format(available - distributed);
      remaining.classList.toggle('over-limit', available - distributed < 0);
    };

    if (addButton) {
      addButton.addEventListener('click', () => {
        const row = template.content.firstElementChild.cloneNode(true);
        const suffix = String(++rowIndex);
        row.querySelectorAll('[id]').forEach(element => {
          element.id = element.id.replace('template', suffix);
        });
        row.querySelectorAll('[aria-controls]').forEach(element => {
          element.setAttribute('aria-controls',
            element.getAttribute('aria-controls').replace('template', suffix));
        });
        list.append(row);
        initializeCaseSearch(row.querySelector('[data-case-search]'));
        update();
      });
    }

    calculator.addEventListener('click', event => {
      const button = event.target.closest('[data-remove-allocation]');
      if (!button) return;
      const row = button.closest('[data-allocation-row]');
      const rows = [...list.querySelectorAll('[data-allocation-row]')];
      if (rows.length === 1) {
        row.querySelectorAll('input').forEach(input => { input.value = ''; });
      } else {
        row.remove();
      }
      update();
    });
    calculator.addEventListener('input', update);
    update();
  });
});
