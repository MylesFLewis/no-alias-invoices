const $=s=>document.querySelector(s);let state,token, busy=false,venueEdit=null,csrfToken='';
const today=()=>{const d=new Date();return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`};
const newToken=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('');
function msg(s){$('#message').textContent=s;}
async function api(path,body){const r=await fetch(path,body?{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrfToken},body:JSON.stringify(body)}:{});if(!r.ok){if(r.status===401)location.assign('/login');let x=await r.json();throw Error(x.error||'Request failed')}return r;}
function node(tag,text,cls){const e=document.createElement(tag);if(text)e.textContent=text;if(cls)e.className=cls;return e;}
function tab(id){if(state?.user?.role!=='admin'&&['settings','users'].includes(id))return;if(id==='users')window.UserAccounts?.refresh().catch(error=>msg(error.message));document.querySelectorAll('main section').forEach(s=>s.hidden=s.id!==id);document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('active',b.dataset.tab===id));}
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>tab(b.dataset.tab));
function venueAllowed(venue,recipient){return !!recipient&&(recipient.id===state.access?.business_contact_id||venue.assigned_contact_id===recipient.id||state.user?.role==='admin'&&venue.assigned_contact_id==null);}
function applyAccess(){
 const admin=state.user.role==='admin';$('#signed-in-user').textContent=state.user.email+(admin?' · Administrator':'');
 document.querySelectorAll('[data-admin]').forEach(e=>e.hidden=!admin);
 for(const id of ['contact-numbering','contact-assigned-venues','contact-payment-days'])$('#'+id).closest('label').hidden=!admin;
 $('#contacts > .hint').textContent=admin?'Save contacts here for future invoices.':'Shared contacts. Ask the administrator to change existing details or numbering.';
 $('#venues > .hint').textContent=admin?'Add a distinct venue name for each address. Use Edit to change an existing venue.':'Shared venue addresses. You can add venues; ask the administrator to edit existing details.';
 const csv=$('#venue-csv-file').closest('.record');if(csv)csv.hidden=!admin;
}
$('#sign-out').onclick=async()=>{try{await api('/api/auth/logout',{});location.assign('/login');}catch(error){msg(error.message);}};
function fillDropdown(select,kind){const previous=select.value;select.replaceChildren();const recipient=state.contacts.find(c=>c.kind==='customer'&&c.name===$('#customer').value);const contacts=state.contacts.filter(c=>c.kind===kind&&(kind!=='venue'||venueAllowed(c,recipient)));const placeholder=node('option',contacts.length?(kind==='customer'?'Choose an invoice recipient':'Choose a venue'):(kind==='customer'?'Add contacts in Contacts first':(state.contacts.some(c=>c.kind==='venue')?'No venues available for this contact':'Add venues in Venues first')));placeholder.value='';if(kind==='venue'){const add=node('option','Add new venue details...');add.value='__new__';add.disabled=!recipient;select.append(add);}select.append(placeholder);contacts.forEach(c=>{const o=node('option',c.name+(kind==='venue'&&c.address?' — '+c.address:''));o.value=kind==='venue'?String(c.id):c.name;select.append(o)});select.value=[...select.options].some(o=>o.value===previous)?previous:'';if(kind==='venue')inlineVenueFields(select);}
function inlineVenueFields(select){const panel=select.closest('.service')?.querySelector('.new-venue-fields');if(!panel)return;const active=select.value==='__new__';panel.hidden=!active;panel.querySelectorAll('input,textarea').forEach(input=>{input.disabled=!active;input.required=active;});}
function selectedVenue(select){const contact=state.contacts.find(c=>c.kind==='venue'&&String(c.id)===select.value);return contact?contact.name+(contact.address?', '+contact.address:''):'';}
function addLine(){const e=node('div',null,'service');e.innerHTML='<div class="grid"><label>Date worked<input type="date" class="worked" required></label><label>Work order number<input class="work-order" maxlength="200" placeholder="Optional"></label><label>Fee (£)<input type="number" class="fee" min="0" step="0.01" required></label></div><label>Venue, town & postcode<select class="venue" required></select></label><div class="new-venue-fields" hidden><label>New venue name<input class="new-venue-name" maxlength="200" disabled></label><label>New venue address<textarea class="new-venue-address" maxlength="500" disabled></textarea></label><p class="hint">Saved in Venues and assigned to the selected invoice contact when the invoice is saved. Preview does not save a venue.</p></div><label>Service provided<input class="description" maxlength="500" required placeholder="Karaoke Set – 8PM – 11PM"></label><label>Other details<textarea class="other-details" maxlength="1000" placeholder="Optional"></textarea></label><button type="button" class="remove">Remove service</button>';e.querySelector('.worked').value=today();e.querySelector('.remove').onclick=()=>{if($('#lines').children.length===1)return msg('Keep at least one service.');e.remove();total()};fillDropdown(e.querySelector('.venue'),'venue');e.querySelector('.venue').addEventListener('change',event=>inlineVenueFields(event.target));e.addEventListener('input',total);$('#lines').append(e)}
function total(){const sum=[...document.querySelectorAll('.fee')].reduce((n,e)=>n+Math.round(Number(e.value)*100),0)-Math.round(Number($('#deposit').value)*100);$('#total').textContent=new Intl.NumberFormat('en-GB',{style:'currency',currency:'GBP'}).format(sum/100)}
function payload(){const contact=state.contacts.find(c=>c.kind==='customer'&&c.name===$('#customer').value);return {customer:$('#customer').value,customer_address:contact?.address||'',customer_contact_name:contact?.contact_name||'',customer_email:contact?.email||'',date:$('#invoice-date').value,deposit:$('#deposit').value,token,email_invoice:$('#email-invoice').checked,email_contact_id:contact?.id??null,email_recipient:contact?.email?.trim()||'',lines:[...document.querySelectorAll('.service')].map(e=>({date:e.querySelector('.worked').value,other_details:e.querySelector('.other-details').value,work_order_number:e.querySelector('.work-order').value,fee:e.querySelector('.fee').value,...(e.querySelector('.venue').value==='__new__'?{new_venue:{name:e.querySelector('.new-venue-name').value,address:e.querySelector('.new-venue-address').value,contact_id:contact?.id??null}}:{venue:selectedVenue(e.querySelector('.venue')),venue_id:Number(e.querySelector('.venue').value)}),service:e.querySelector('.description').value}))}}
async function load(){state=await(await api('/api/state')).json();applyAccess();const brand=state.branding?.business_name||state.settings.business||'Invoices';$('#business-heading').textContent=brand;document.title=brand==='Invoices'?'Invoices':brand+' · Invoices';fillDropdown($('#customer'),'customer');updateNext();document.querySelectorAll('.venue').forEach(s=>fillDropdown(s,'venue'));$('#smtp-status').textContent=state.smtp?.message||'Email is not configured.';renderMicrosoft();const history=$('#invoice-history');history.replaceChildren();if(!state.invoices.length)history.append(node('p','No invoices saved yet.','hint'));state.invoices.forEach(i=>{const e=node('div',null,'record');e.append(node('strong',`#${i.number} · ${i.customer}`),node('p',`${i.date} · £${((i.lines.reduce((n,l)=>n+l.fee,0)-i.deposit)/100).toFixed(2)}`));if(i.booking_reference!==null&&i.booking_reference!==undefined)e.append(node('p','Booking: '+(i.booking_reference||'Completed enquiry'),'hint'));const a=node('a','Download PDF');a.href=`/api/invoices/${i.id??Number(i.number)}/pdf`;e.append(a);const email=node('div');email.dataset.mailInvoice=String(i.id);renderEmail(email,i);e.append(email);if(state.user.role==='admin'&&i===state.invoices[0]&&!['sending','uncertain'].includes(i.email?.status)){const b=node('button','Remove latest test invoice','remove');b.style.marginLeft='12px';b.onclick=()=>{const sent=i.email?.status==='sent';const confirmation=prompt(sent?`Invoice ${i.number} has already been emailed. Deleting it cannot recall that email. This permanently removes the invoice and its PDF and resets the next number to ${i.number}. Only continue if this was a test invoice. Type ${i.number} to confirm.`:`This permanently removes invoice ${i.number} and its PDF, and resets the next number to ${i.number}. Only use this for a test invoice that has not been issued. Type ${i.number} to confirm.`);if(confirmation===null)return;if(confirmation!==i.number)return msg('Invoice number did not match. Nothing was removed.');work(async()=>{const r=await(await api('/api/invoices/remove-latest-test',{id:i.id??Number(i.number),confirm:confirmation})).json();token=newToken();await load();msg(r.warning||`Test invoice removed. Next invoice: ${r.next}.`)})};e.append(b)}history.append(e)});fillVenueContacts();renderDetails('customer','contact','contacts');renderDetails('venue','venue','venues');renderAssignedVenues();if(state.user.role==='admin'){settingsForm();window.InvoiceEmailEditor.load(state)}}
function fillVenueContacts(){const select=$('#venue-contact'),previous=select.value;select.replaceChildren();const shared=node('option','Available to all contacts');shared.value='';shared.disabled=state.user.role!=='admin';select.append(shared);select.required=state.user.role!=='admin';state.contacts.filter(c=>c.kind==='customer').forEach(c=>{const o=node('option',c.name);o.value=String(c.id);select.append(o)});select.value=[...select.options].some(o=>o.value===previous)?previous:'';}
function resetVenueForm(){
  venueEdit=null;$('#venue-form').reset();$('#venue-save').textContent='Add venue';$('#venue-cancel').hidden=true;
  $('#venue-edit-status').textContent='Adding a new venue. Use a distinct name for each property.';
}
$('#venue-cancel').onclick=resetVenueForm;
function renderDetails(kind,prefix,section){const list=$('#saved-'+section);list.replaceChildren();const entries=state.contacts.filter(c=>c.kind===kind);if(!entries.length)list.append(node('p',kind==='customer'?'No contacts saved yet.':'No venues saved yet.','hint'));entries.forEach(c=>{const e=node('div',null,'record');e.append(node('strong',c.name));for(const value of [kind==='customer'?c.contact_name:'',c.address,kind==='customer'?c.email:''])if(value)e.append(node('p',value));const b=node('button','Edit','secondary');b.onclick=()=>{if(kind==='venue'&&$('#venue-save').disabled)return;$('#'+prefix+'-name').value=c.name;$('#'+prefix+'-address').value=c.address;if(kind==='venue'){
 venueEdit={id:c.id,expected:{name:c.name,address:c.address,assigned_contact_id:c.assigned_contact_id}};
 $('#venue-contact').value=c.assigned_contact_id==null?'':String(c.assigned_contact_id);
 $('#venue-save').textContent='Save venue changes';$('#venue-cancel').hidden=false;
 $('#venue-edit-status').textContent='Editing '+c.name+'. Renaming updates this same venue. Cancel edit to add another venue.';
 }if(kind==='customer'){$('#contact-person').value=c.contact_name||'';$('#contact-email').value=c.email||'';$('#contact-payment-days').value=c.payment_term_days??'';$('#contact-numbering').checked=!!c.separate_numbering;$('#contact-prefix').value=c.invoice_prefix||'';$('#contact-next').value=c.next_invoice_number||1;numberingFields();$('#contact-assigned-venues').checked=!!c.has_assigned_venues;renderAssignedVenues();}$('#'+prefix+'-name').focus()};if(kind==='customer'&&c.payment_term_days!=null)e.append(node('p',`Payment term: ${c.payment_term_days} days`,'hint'));if(kind==='venue'&&c.assigned_contact_id!=null){const owner=state.contacts.find(x=>x.id===c.assigned_contact_id);e.append(node('p','Assigned to: '+(owner?.name||'Contact'),'hint'));}if(kind==='customer'&&c.separate_numbering)e.append(node('p',`Next invoice: ${c.invoice_prefix}${String(c.next_invoice_number).padStart(4,'0')}`,'hint'));const del=node('button','Delete','remove');del.style.marginLeft='12px';del.onclick=()=>{if(busy)return;const type=kind==='customer'?'contact':'venue';const effect=kind==='customer'?'Any assigned venues will become available to all contacts.':'It will be removed from venue selections.';if(!confirm(`Delete ${type} "${c.name}"? ${effect} Existing invoices and PDFs will be kept.`))return;if(!confirm(`Final confirmation: permanently delete ${type} "${c.name}"? This cannot be undone.`))return;work(async()=>{await api('/api/contacts/delete',{id:c.id,confirm_name:c.name,confirmed:true});if(kind==='venue'&&venueEdit?.id===c.id)resetVenueForm();if($('#'+prefix+'-name').value===c.name){$('#'+prefix+'-form').reset();if(kind==='customer')numberingFields();}clearCsvPreview();await load();msg(type==='contact'?'Contact deleted. Assigned venues are now shared.':'Venue deleted.');});};if(state.user.role==='admin')e.append(b,del);list.append(e)})}
function updateNext(){
 const contact=state.contacts.find(c=>c.kind==='customer'&&c.name===$('#customer').value),user=state.user;
 const own=user.role!=='admin'&&contact?.id===state.access?.business_contact_id;
 const next=user.prefix+(own?String(user.dad_next).padStart(4,'0'):contact?.separate_numbering?contact.invoice_prefix+String(contact.next_invoice_number).padStart(4,'0'):state.next);
 $('#next').textContent='Next invoice: '+next;
 $('#venue-access-hint').textContent=contact?.id===state.access?.business_contact_id?'All saved venues are available when invoicing your administrator’s business.':user.role!=='admin'?'Choose from this client’s assigned venues, or add new venue details.':'';
 updateEmailControls();
}
function numberingFields(){const enabled=$('#contact-numbering').checked;$('#contact-number-fields').hidden=!enabled;for(const id of ['contact-prefix','contact-next']){$('#'+id).disabled=!enabled;$('#'+id).required=enabled;}}
$('#contact-numbering').onchange=numberingFields;$('#customer').onchange=()=>{$('#email-invoice').checked=false;updateNext();document.querySelectorAll('.venue').forEach(select=>{if(select.value==='__new__')select.value='';fillDropdown(select,'venue');});};numberingFields();
function venueAssignmentFields(){const enabled=$('#contact-assigned-venues').checked;$('#contact-venue-fields').hidden=!enabled;document.querySelectorAll('#contact-venue-options input').forEach(input=>input.disabled=!enabled||input.dataset.reserved==='true');}
function renderAssignedVenues(){const current=state.contacts.find(c=>c.kind==='customer'&&c.name===$('#contact-name').value);const list=$('#contact-venue-options');list.replaceChildren();const venues=state.contacts.filter(c=>c.kind==='venue');if(!venues.length)list.append(node('p','Save venues under Venues first.','hint'));venues.forEach(venue=>{const owner=state.contacts.find(c=>c.id===venue.assigned_contact_id);const reserved=venue.assigned_contact_id!=null&&venue.assigned_contact_id!==current?.id;const label=node('label',null,'check');const input=node('input');input.type='checkbox';input.value=venue.id;input.checked=venue.assigned_contact_id!=null&&venue.assigned_contact_id===current?.id;input.dataset.reserved=String(reserved);label.append(input,node('span',venue.name+(venue.address?' — '+venue.address:'')+(reserved?' (assigned to '+(owner?.name||'another contact')+')':'')));list.append(label)});venueAssignmentFields();}
$('#contact-assigned-venues').onchange=venueAssignmentFields;$('#contact-name').addEventListener('change',renderAssignedVenues);
const labels={name:'Your name',business:'Business / DJ name',address:'Business address',phone:'Phone',email:'Email',website:'Website (without https://)',account_name:'Account name',account_number:'Account number',sort_code:'Sort code',terms:'Payment terms'};
function settingsForm(){const f=$('#settings-form');f.replaceChildren();Object.entries(labels).forEach(([key,label])=>{const l=node('label',label);const input=node(key==='terms'?'textarea':'input');input.name=key;input.value=state.settings[key];l.append(input);f.append(l)});const l=node('label','Next invoice number');const n=node('input');n.type='number';n.min='1';n.name='next_number';n.value=Number(state.next);l.append(n);f.append(l,node('p','Saved invoices keep the business and payment details used when they were created.','hint'),node('button','Save settings'))}
async function downloadResponse(r,name){const url=URL.createObjectURL(await r.blob());const a=node('a');a.href=url;a.download=name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),60000)}
async function work(fn){if(busy)return;busy=true;$('#save').disabled=$('#preview').disabled=true;msg('Working…');try{await fn()}catch(e){msg(e.message)}finally{busy=false;$('#save').disabled=$('#preview').disabled=false}}
$('#add-line').onclick=addLine;$('#deposit').oninput=total;
$('#preview').onclick=()=>{if(!$('#invoice-form').reportValidity())return;work(async()=>{await downloadResponse(await api('/api/preview',payload()),'Invoice-preview.pdf');msg('Draft preview generated. No invoice number was used.')})};
$('#invoice-form').onsubmit=e=>{e.preventDefault();work(async()=>{const result=await(await api('/api/invoices',payload())).json();token=newToken();$('#email-invoice').checked=false;$('#lines').replaceChildren();addLine();$('#deposit').value='0';total();try{await load();await downloadResponse(await api(`/api/invoices/${result.id??Number(result.number)}/pdf`),`${result.number} Invoice.pdf`);msg([`Invoice ${result.number} saved.`,result.email?`Email ${emailLabels[result.email.status]||result.email.status} to ${result.email.recipient}. Check History for delivery status.`:'You can download it again from History.',result.warning].filter(Boolean).join(' '))}catch(e){msg(`Invoice ${result.number} was saved. Refresh and open History to download it and check any requested email delivery. ${e.message}`)}})};
for(const [prefix,kind] of [['contact','customer'],['venue','venue']]){$('#'+prefix+'-form').onsubmit=async e=>{e.preventDefault();const submit=e.target.querySelector('button');if(submit.disabled)return;submit.disabled=true;if(kind==='venue')$('#venue-cancel').disabled=true;try{await api('/api/contacts',{kind,name:$('#'+prefix+'-name').value,address:$('#'+prefix+'-address').value,...(kind==='customer'?{contact_name:$('#contact-person').value,email:$('#contact-email').value,payment_term_days:$('#contact-payment-days').value===''?null:Number($('#contact-payment-days').value),separate_numbering:$('#contact-numbering').checked,invoice_prefix:$('#contact-prefix').value,next_invoice_number:Number($('#contact-next').value),has_assigned_venues:$('#contact-assigned-venues').checked,assigned_venue_ids:[...document.querySelectorAll('#contact-venue-options input:checked')].map(input=>Number(input.value))}:{...(venueEdit?{id:venueEdit.id,expected:venueEdit.expected}:{}),assigned_contact_id:$('#venue-contact').value===''?null:Number($('#venue-contact').value)})});if(kind==='venue')resetVenueForm();clearCsvPreview();await load();msg(kind==='customer'?'Contact saved.':'Venue saved.')}catch(e){msg(e.message)}finally{submit.disabled=false;if(kind==='venue')$('#venue-cancel').disabled=false}};}
$('#settings-form').onsubmit=async e=>{e.preventDefault();try{await api('/api/settings',Object.fromEntries(new FormData(e.target)));await load();msg('Settings saved.')}catch(e){msg(e.message)}};
let venueCsvText='',venueCsvPreview=null;
function clearCsvPreview(){venueCsvText='';venueCsvPreview=null;$('#venue-csv-results').hidden=true;$('#venue-csv-import').disabled=true;}
$('#venue-csv-file').onchange=clearCsvPreview;
$('#venue-csv-preview').onclick=()=>work(async()=>{clearCsvPreview();const file=$('#venue-csv-file').files[0];if(!file)throw Error('Choose a CSV file first.');if(file.size>1024*1024)throw Error('Choose a CSV file up to 1 MB.');let content;try{content=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer())}catch{throw Error('Save the CSV using UTF-8 encoding and try again.')}const plan=await(await api('/api/venues/csv-preview',{csv:content})).json();venueCsvText=content;venueCsvPreview=plan;const body=$('#venue-csv-table tbody');body.replaceChildren();plan.rows.forEach(row=>{const tr=node('tr');for(const value of [String(row.row),row.name,row.address,row.company,row.error||row.action])tr.append(node('td',value));if(row.error)tr.className='csv-error';body.append(tr)});$('#venue-csv-summary').textContent=`${plan.counts.Create} new · ${plan.counts.Update} updates · ${plan.counts.Unchanged} unchanged · ${plan.errors} errors`;$('#venue-csv-results').hidden=false;$('#venue-csv-import').disabled=!plan.can_import;msg(plan.can_import?'Preview ready. Review the changes, then choose Import venues.':'Fix the CSV errors and preview again. Nothing has been imported.')});
$('#venue-csv-import').onclick=()=>work(async()=>{if(!venueCsvPreview?.can_import)throw Error('Preview a valid CSV first.');$('#venue-csv-import').disabled=true;try{const result=await(await api('/api/venues/csv-import',{csv:venueCsvText,preview_hash:venueCsvPreview.preview_hash})).json();clearCsvPreview();$('#venue-csv-file').value='';await load();msg(`Venues imported: ${result.counts.Create} created, ${result.counts.Update} updated, ${result.counts.Unchanged} unchanged.`)}catch(error){clearCsvPreview();throw error}});

const emailLabels={pending:'queued',sending:'sending',sent:'accepted by mail server',failed:'failed',uncertain:'delivery uncertain'};
function updateEmailControls(){
  const contact=state.contacts.find(c=>c.kind==='customer'&&c.name===$('#customer').value);
  const enabled=!!state.smtp?.configured&&!!contact?.email?.trim();
  $('#email-invoice').disabled=!enabled;
  if(!enabled)$('#email-invoice').checked=false;
  $('#email-recipient').textContent=!state.smtp?.configured?'Set up SMTP in the container to enable email.':!contact?'Choose a saved contact.':!contact.email?.trim()?'Save an email address for this contact to enable email.':`Send to: ${contact.email.trim()}. Saving with the checkbox selected emails the final PDF; previews never send email.`;
  $('#save').textContent=$('#email-invoice').checked?'Save, download & email invoice':'Save invoice & download';
}
$('#email-invoice').onchange=updateEmailControls;
function renderEmail(target,invoice){
  const wasOpen=target.querySelector('details')?.open;target.replaceChildren();if(!invoice.email)return;
  const email=invoice.email;
  target.append(node('p',`${email.label||emailLabels[email.status]||email.status} · ${email.recipient}`,'hint'));
  if(email.last_error)target.append(node('p',email.last_error,'hint'));
  const details=node('details');details.open=!!wasOpen;details.append(node('summary','Email details'));
  if(email.guidance)details.append(node('p',email.guidance,'hint'));
  if(!email.history_available)details.append(node('p','Detailed attempt history is unavailable for emails sent before this update.','hint'));
  const stamp=value=>value==null?'Not recorded':new Date(value*1000).toLocaleString('en-GB',{timeZone:'Europe/London',timeZoneName:'short'});
  for(const attempt of email.attempts||[]){
    const entry=node('div',null,'record');
    entry.append(node('strong','Attempt '+attempt.ref),node('p',`Provider: ${{smtp:'SMTP',microsoft_graph:'Microsoft'}[attempt.provider]||'Unknown'} · ${attempt.state}${attempt.category?' · '+attempt.category.replaceAll('_',' '):''}`),node('p',`Queued: ${stamp(attempt.queued_at)} · Started: ${stamp(attempt.started_at)} · Finished: ${stamp(attempt.finished_at)}`,'hint'));
    if(attempt.protocol_code!=null)entry.append(node('p','Provider response code: '+attempt.protocol_code,'hint'));
    if(attempt.retry_after!=null)entry.append(node('p','Provider requested waiting at least '+attempt.retry_after+' seconds before another attempt. Retries remain manual.','hint'));
    for(const [key,label] of [['request_id','Microsoft request ID'],['client_request_id','Client request ID']])if(attempt[key])entry.append(node('p',label+': '+attempt[key],'hint'));
    details.append(entry);
  }
  target.append(details);
  if(['failed','uncertain'].includes(email.status)){
    const retry=node('button','Retry email','secondary');
    retry.onclick=()=>{if(busy)return;if(!confirm(`Retry invoice ${invoice.number} to ${email.recipient}? Check the inbox or provider logs first: a previous attempt may have delivered it. This sends the same saved PDF to the original address.`))return;work(async()=>{await api('/api/invoices/email-retry',{id:invoice.id,recipient:email.recipient,confirmed:true});await load();msg(`Email queued for invoice ${invoice.number}. Check History for the result.`)});};
    target.append(retry);
  }
}
setInterval(async()=>{
  if(busy||!state?.invoices.some(i=>['pending','sending'].includes(i.email?.status)))return;
  try{
    const fresh=await(await api('/api/state')).json();
    for(const invoice of state.invoices){const updated=fresh.invoices.find(i=>i.id===invoice.id);if(!updated)continue;invoice.email=updated.email;const target=document.querySelector(`[data-mail-invoice="${invoice.id}"]`);if(target)renderEmail(target,invoice);}
  }catch{} // History refresh also exposes persisted delivery status.
},5000);

let microsoftFlow=null,microsoftTimer=null,microsoftBusy=false;
let microsoftOwner;
function connectionOwner(){
  if(microsoftOwner)return microsoftOwner;
  try{microsoftOwner=sessionStorage.getItem('microsoft-connection-owner');}catch{}
  if(!/^[0-9a-f]{64}$/.test(microsoftOwner||'')){microsoftOwner=newToken()+newToken();try{sessionStorage.setItem('microsoft-connection-owner',microsoftOwner)}catch{}}
  return microsoftOwner;
}
function renderMicrosoft(){
  const config=state?.microsoft||{};
  $('#microsoft-status').textContent=!config.enabled?'Set EMAIL_PROVIDER=microsoft_graph and MICROSOFT_CLIENT_ID in the container to enable Microsoft sign-in.':config.message;
  $('#microsoft-connect').disabled=microsoftBusy||!config.enabled||!config.configured;
  $('#microsoft-connect').textContent=config.connected?'Reconnect Microsoft account':'Connect Microsoft account';
  $('#microsoft-disconnect').hidden=!config.connected&&microsoftFlow?.status!=='other_browser';
  $('#microsoft-disconnect').textContent=config.connected?'Disconnect':'Cancel pending connection';
  $('#microsoft-disconnect').disabled=microsoftBusy;
  $('#microsoft-flow').hidden=!microsoftFlow||['idle','other_browser'].includes(microsoftFlow.status);
  $('#microsoft-confirm').hidden=microsoftFlow?.status!=='ready';
  $('#microsoft-confirm').disabled=$('#microsoft-cancel').disabled=microsoftBusy;
  const signin=microsoftFlow?.verification_uri;
  if(['https://microsoft.com/devicelogin','https://www.microsoft.com/devicelogin','https://microsoft.com/link','https://www.microsoft.com/link'].includes(signin))$('#microsoft-signin-link').href=signin;
  else $('#microsoft-signin-link').removeAttribute('href');
  $('#microsoft-code').textContent=microsoftFlow?.user_code||'';
  $('#microsoft-progress').textContent=microsoftFlow?.status==='ready'?`Signed in as ${microsoftFlow.username}. Check this is the mailbox to use, then choose Use this account.`:microsoftFlow?.message|| (microsoftFlow?.status==='pending'?`Waiting for Microsoft sign-in. Code expires at ${new Date(microsoftFlow.expires_at*1000).toLocaleTimeString()}. Your current connection is kept until you confirm the new mailbox.`:'');
}
async function microsoftRequest(action,extra={}){
  return (await api('/api/microsoft/'+action,{owner:connectionOwner(),...extra})).json();
}
async function refreshMailConnection(){
  const fresh=await(await api('/api/state')).json();state.smtp=fresh.smtp;state.microsoft=fresh.microsoft;
  $('#smtp-status').textContent=state.smtp?.message||'Email is not configured.';updateEmailControls();renderMicrosoft();
}
async function pollMicrosoft(){
  clearTimeout(microsoftTimer);
  if(microsoftBusy){microsoftTimer=setTimeout(pollMicrosoft,5000);return;}
  microsoftBusy=true;
  try{
    microsoftFlow=await microsoftRequest('status');
    if(microsoftFlow.status==='other_browser')$('#microsoft-notice').textContent='A connection is in progress in another browser.';
    if(['pending','starting'].includes(microsoftFlow.status))microsoftTimer=setTimeout(pollMicrosoft,Math.max(5,microsoftFlow.retry_after||5)*1000);
  }catch(error){$('#microsoft-notice').textContent=error.message;}
  finally{microsoftBusy=false;renderMicrosoft();}
}
async function microsoftWork(fn){
  if(microsoftBusy)return;microsoftBusy=true;renderMicrosoft();$('#microsoft-notice').textContent='';clearTimeout(microsoftTimer);
  try{await fn()}catch(error){$('#microsoft-notice').textContent=error.message}
  finally{microsoftBusy=false;renderMicrosoft();if(['pending','starting'].includes(microsoftFlow?.status))microsoftTimer=setTimeout(pollMicrosoft,Math.max(5,microsoftFlow.retry_after||5)*1000);}
}
$('#microsoft-connect').onclick=()=>microsoftWork(async()=>{microsoftFlow=await microsoftRequest('start');});
$('#microsoft-confirm').onclick=()=>microsoftWork(async()=>{await microsoftRequest('confirm',{confirmed:true,username:microsoftFlow?.username});microsoftFlow=null;await refreshMailConnection();$('#microsoft-notice').textContent='Microsoft mailbox connected. Invoice email is ready.';});
$('#microsoft-cancel').onclick=()=>microsoftWork(async()=>{await microsoftRequest('cancel');microsoftFlow=null;$('#microsoft-notice').textContent='Connection attempt cancelled. The previous mailbox connection was kept.';});
$('#microsoft-disconnect').onclick=()=>{if(!confirm('Disconnect Microsoft on this server? Pending sign-in attempts will be cancelled. Existing invoices and emails already sent are kept. You can reconnect later.'))return;microsoftWork(async()=>{await microsoftRequest('disconnect',{confirmed:true});microsoftFlow=null;await refreshMailConnection();$('#microsoft-notice').textContent='Microsoft credentials removed from this server. To revoke the app permission at Microsoft as well, remove it in your Microsoft account privacy settings.';});};

(async()=>{try{const authentication=await(await fetch('/api/auth/state')).json();if(!authentication.user){location.replace('/login');return;}csrfToken=authentication.csrf;token=newToken();$('#invoice-date').value=today();await load();addLine();tab('create');if(state.microsoft?.enabled&&state.microsoft?.configured)pollMicrosoft()}catch(e){msg(e.message)}})();
