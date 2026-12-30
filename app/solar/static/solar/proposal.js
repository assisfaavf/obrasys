const financing = document.querySelector('#id_financing');
const options = document.querySelector('[data-financing-options]');
const rows = options.querySelectorAll('[data-financing-factor]');
const total = document.querySelector('#id_total');
const currency = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });

function readCents(input) {
  let value = input.trim();
  if (/^[0-9]{1,3}(\.[0-9]{3})+(,[0-9]{1,2})?$/.test(value)) {
    value = value.replaceAll('.', '');
  }
  const match = /^([0-9]+)(?:[,.]([0-9]{1,2}))?$/.exec(value);
  return match ? BigInt(match[1]) * 100n + BigInt((match[2] || '').padEnd(2, '0')) : 0n;
}

function updateFinancing() {
  const cents = readCents(total.value);
  options.hidden = !financing.checked;

  for (const row of rows) {
    const choice = row.querySelector('input[type="checkbox"]');
    const amount = row.querySelector('[data-financing-amount]');
    const field = amount.querySelector('input');
    choice.disabled = !financing.checked;
    amount.hidden = !financing.checked || !choice.checked;
    field.disabled = amount.hidden;

    const [intPart = '0', fracPart = ''] = String(row.dataset.financingFactor || '0').trim().split('.');
    const factor = BigInt((intPart || '0') + fracPart);
    const divisor = 10n ** BigInt(fracPart.length + 2);
    const scaled = cents * factor;
    const whole = scaled / divisor;
    const remainder = scaled % divisor;
    const roundUp = remainder * 2n > divisor || (remainder * 2n === divisor && whole % 2n === 1n);
    const automatic = whole + BigInt(roundUp);
    field.placeholder = cents > 0n ? currency.format(automatic) : 'Automático';
  }
}

financing.addEventListener('change', updateFinancing);
options.addEventListener('change', updateFinancing);
total.addEventListener('input', updateFinancing);
updateFinancing();
