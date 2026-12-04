(() => {
  const enabled = document.querySelector('#id_include_simulation');
  const simulation = document.querySelector('[data-solar-simulation]');
  const rateio = document.querySelector('#id_rateio');
  const count = document.querySelector('#id_recipient_count');
  const generatorConsumes = document.querySelector('#id_generator_consumes');
  const profile = document.querySelector('#id_profile');
  const recipientSection = simulation.querySelector('[data-solar-recipients]');
  const list = recipientSection.querySelector('[data-recipient-list]');
  const rowTemplate = recipientSection.querySelector('[data-recipient-template]');
  const totalForms = document.querySelector('#id_recipients-TOTAL_FORMS');

  function setActive(element, active) {
    element.hidden = !active;
    for (const input of element.querySelectorAll('input, select, textarea, button')) {
      input.disabled = !active;
    }
  }

  function updateSimulation() {
    setActive(simulation, enabled.checked);
    if (!enabled.checked) return;

    setActive(simulation.querySelector('[data-direct-consumption]'), generatorConsumes.checked);
    setActive(simulation.querySelector('[data-custom-irradiation]'), profile.value === 'custom');
    for (const field of simulation.querySelectorAll('[data-unit-consumption]')) {
      if (!recipientSection.contains(field)) setActive(field, generatorConsumes.checked);
    }

    setActive(simulation.querySelector('[data-recipient-count]'), rateio.checked);
    setActive(recipientSection, rateio.checked);
    if (!rateio.checked) return;

    const activeCount = Number.isInteger(count.valueAsNumber)
      ? Math.min(Math.max(count.valueAsNumber, 0), Number(count.max)) : 0;
    while (list.children.length < activeCount) {
      const index = list.children.length;
      const row = rowTemplate.content.firstElementChild.cloneNode(true);
      for (const element of row.querySelectorAll('[id], [name], [for], [aria-describedby]')) {
        for (const attribute of ['id', 'name', 'for', 'aria-describedby']) {
          if (element.hasAttribute(attribute)) {
            element.setAttribute(attribute, element.getAttribute(attribute).replaceAll('__prefix__', index));
          }
        }
      }
      row.querySelector('legend').textContent = `Beneficiária ${index + 1}`;
      list.append(row);
    }
    totalForms.value = activeCount;
    recipientSection.querySelector('[data-share-single]').hidden = activeCount !== 1;
    for (const [index, row] of Array.from(list.children).entries()) {
      const active = index < activeCount;
      setActive(row, active);
      setActive(row.querySelector('[data-unit-share]'), active && activeCount > 1);
    }
  }

  for (const input of [enabled, rateio, generatorConsumes, profile]) {
    input.addEventListener('change', updateSimulation);
  }
  count.addEventListener('input', updateSimulation);
  window.addEventListener('pageshow', updateSimulation);
  updateSimulation();
  document.querySelector('#estimativas')?.focus();
})();
