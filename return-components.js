'use strict';

function mountComponentInspection(container, api, orderId,
  today = new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Kolkata'}).format(new Date())) {
  const conditions = ['sellable', 'damaged', 'missing', 'wrong'];
  const opener = document.createElement('button');
  opener.type = 'button';
  opener.textContent = 'Inspect bundle components';
  const panel = document.createElement('div');
  container.append(opener, panel);

  const element = (tag, text) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    return node;
  };

  function editor(row, status) {
    const form = element('form');
    const fields = new Map();
    form.append(element('p', 'Account for every item originally dispatched, including missing items.'));
    for (const component of row.components) {
      const group = element('fieldset');
      group.append(element('legend', component.sku + ' · ' + component.expected + ' dispatched'));
      const inputs = {};
      for (const condition of conditions) {
        const label = element('label', condition[0].toUpperCase() + condition.slice(1));
        const input = element('input');
        Object.assign(input, {type:'number', min:0, max:component.expected, step:1, required:true,
          value:row.outcome[component.product_id]?.[condition] ?? 0});
        label.append(input);
        group.append(label);
        inputs[condition] = input;
      }
      fields.set(component.product_id, inputs);
      form.append(group);
    }
    const dateLabel = element('label', 'Inspection date');
    const date = element('input');
    Object.assign(date, {type:'date', required:true, min:row.dispatched_on, max:today,
      value:row.effective_on || today});
    dateLabel.append(date);
    const notesLabel = element('label', 'Notes');
    const notes = element('input');
    notes.value = row.notes || '';
    notesLabel.append(notes);
    const save = element('button', 'Save component inspection');
    save.type = 'submit';
    form.append(dateLabel, notesLabel, save);
    form.onsubmit = async event => {
      event.preventDefault();
      const outcome = Object.fromEntries([...fields].map(([id, inputs]) =>
        [id, Object.fromEntries(conditions.map(condition => [condition, inputs[condition].valueAsNumber]))]));
      save.disabled = true;
      try {
        await api('/api/return-components', {order_id:orderId, item_id:row.item_id,
          effective_on:date.value, notes:notes.value, outcome});
        Object.assign(row, {outcome, effective_on:date.value, notes:notes.value});
        status.textContent = 'Inspection saved. Use Sync marketplace inspections in Stock & Accounts to apply it.';
      } catch (error) {
        status.textContent = error.message;
      } finally {
        save.disabled = false;
      }
    };
    return form;
  }

  opener.onclick = async () => {
    opener.disabled = true;
    const status = element('p', 'Loading dispatched components…');
    status.setAttribute('role', 'status');
    panel.replaceChildren(status);
    try {
      const rows = await api('/api/return-components?id=' + encodeURIComponent(orderId));
      if (!rows.length) {
        status.textContent = 'No returned bundle with a matching warehouse dispatch was found.';
        return;
      }
      const picker = element('select');
      const label = element('label', 'Returned order item');
      for (const row of rows) {
        const option = element('option', row.sku + ' · ' + row.item_id);
        option.value = row.item_id;
        picker.append(option);
      }
      label.append(picker);
      const body = element('div');
      picker.onchange = () => {
        status.textContent = '';
        body.replaceChildren(editor(rows.find(row => String(row.item_id) === picker.value), status));
      };
      panel.replaceChildren(label, body, status);
      picker.onchange();
    } catch (error) {
      status.textContent = error.message;
    } finally {
      opener.disabled = false;
    }
  };
}
