'use strict';
const tg=window.Telegram?.WebApp;
const $=s=>document.querySelector(s);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const paths={drop:'M12 3S5 11 5 15a7 7 0 0014 0c0-4-7-12-7-12Z',home:'m3 10 9-7 9 7v11h-6v-7H9v7H3Z',box:'m3 7 9-4 9 4-9 4-9-4Zm0 0v10l9 4 9-4V7M12 11v10',pin:'M20 10c0 6-8 12-8 12S4 16 4 10a8 8 0 1116 0ZM12 7a3 3 0 100 6 3 3 0 000-6Z',clock:'M12 8v5l3 2M22 12a10 10 0 11-20 0 10 10 0 0120 0Z',check:'m5 12 4 4L19 6',truck:'M2 5h12v12H2ZM14 10h4l4 5v2h-8M7 19a2 2 0 110-4 2 2 0 010 4ZM18 19a2 2 0 110-4 2 2 0 010 4Z',user:'M20 21v-2a7 7 0 00-14 0v2M16 7a4 4 0 11-8 0 4 4 0 018 0Z',phone:'M5 3h4l2 5-3 2c2 3 3 4 6 6l2-3 5 2v4c-1 5-7 1-12-3S1 4 5 3Z',refresh:'M20 7a9 9 0 10 1 8M20 3v5h-5',back:'m15 5-7 7 7 7',shield:'m12 2 9 4v7c0 5-9 9-9 9S3 18 3 13V6l9-4Zm-4 10 3 3 5-5',headset:'M3 14v-3a9 9 0 0118 0v3M3 13h4v7H3ZM17 13h4v7h-4M21 20c0 2-5 2-7 2',grid:'M3 3h7v7H3ZM14 3h7v7h-7ZM3 14h7v7H3ZM14 14h7v7h-7Z'};
const flatIcon=n=>`<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[n]||paths.drop}"/></svg>`;
let iconSerial=0;
function icon(n){const id='ice-icon-'+(++iconSerial);return `<svg class="icon ice-icon" viewBox="0 0 32 32" aria-hidden="true"><defs><linearGradient id="${id}" x2=".8" y2="1"><stop stop-color="#f5fcff"/><stop offset=".45" stop-color="#91d8ff"/><stop offset="1" stop-color="#1685bb"/></linearGradient></defs><path d="${paths[n]||paths.drop}" transform="translate(4 5)" fill="none" stroke="#001729" stroke-width="3" opacity=".55"/><path d="${paths[n]||paths.drop}" transform="translate(4 3)" fill="url(#${id})" fill-opacity=".25" stroke="url(#${id})" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/></svg>`}
function deliveryProgress(o){const step=stateOrder.indexOf(o.state);return `<div class="delivery-progress" role="img" aria-label="${esc(stateNames[o.state])}">${stateOrder.map((_,i)=>`<span class="${i<=step?'passed':''} ${i===step?'current':''}"></span>`).join('')}</div>`}
let bottleSerial=0;
function bottle(){return `<img class="bottle" src="/assets/winter-bottle.webp" width="780" height="1040" alt="Арал суўлары" decoding="async">`}

const brand=`<div class="brand"><svg viewBox="0 0 40 48" aria-hidden="true"><path d="M20 2S3 23 3 31a17 17 0 0034 0C37 23 20 2 20 2Z" fill="#1263e9"/><path d="M9 30q11-10 22 0M10 36q10-8 20 0" fill="none" stroke="white" stroke-width="2.5"/></svg><div>ARAL SUWLARI<small>${tr("Суў жеткерип бериў хызмети")}</small></div></div>`;
const stateNames={pending:tr("Қабыл етилиўде"),accepted:tr("Тастыйықланды"),assigned:tr("Курьер белгиленди"),en_route:tr("Жолда"),arrived:tr("Мәнзилге жетти"),cancelled:tr("Бийкар етилди"),delivered:tr("Тапсырылды")};
const stateOrder=['pending','accepted','assigned','en_route','arrived','delivered'];
let state={demo:false,role:'customer',roles:['customer'],user:{name:''},page:'home',orders:[],couriers:[],slots:{},bottles:[],size:20,handled:0,plain:0,filter:'all',search:'',busy:false,error:'',detail:null,requestId:crypto.randomUUID(),form:{name:'',phone:'',address:'',bottle:0,slot:'now',payment:'cash',latitude:null,longitude:null}};
function toast(message){$('#toast').textContent=tr(message);$('#toast').classList.add('visible');setTimeout(()=>$('#toast').classList.remove('visible'),4500)}
async function api(path,body){const r=await fetch('/api'+path,{method:body?'POST':'GET',cache:'no-store',headers:{'Authorization':'tma '+(tg?.initData||''),'Content-Type':'application/json','Accept-Language':locale,...(state.demo?{'X-Demo-Role':state.role}:{})},...(body?{body:JSON.stringify(body)}:{})});const d=await r.json();if(!r.ok)throw Error(tr(d.error)||tr("Байланыс қатеси."));return d}
async function refresh(){const role=state.role;const d=await api('/orders?view='+role);const couriers=role==='admin'?(await api('/couriers')).couriers:[];if(state.role!==role)return;state.orders=d.orders;state.couriers=couriers;if(role==='customer')state.purchased=d.purchased}
async function boot(){try{const config=await (await fetch('/config.json')).json();state.demo=config.demo;document.documentElement.dataset.season=config.seasonalTheme||'none';await identify();render()}catch(e){$('#app').innerHTML=`<main class="shell"><div class="topbar">${brand}</div><div class="card empty">${icon('shield')}<h2>${locale==="ru"?"Откройте через Telegram":"Telegram "+tr("арқалы кириңиз")}</h2><p>${esc(tr(e.message))}</p><button class="primary" data-action="reload">${tr("Қайта жүклеў")}</button></div></main>`}}
async function identify(){const me=await api('/me');if(me.language&&(me.language==='ru')!==(locale==='ru')){const url=new URL(location.href);url.searchParams.set('lang',me.language);location.replace(url);return}state.pricing=me.pricing;state.purchased=me.purchased;state.card=me.card;state.user=me.user;state.roles=me.roles;state.slots=me.slots;state.bottles=me.bottles;if(!state.demo&&state.roles.includes('admin'))state.role='admin';else if(!state.demo&&state.roles.includes('courier'))state.role='courier';state.form.name=me.user.name;state.form.phone=me.user.phone||'';await refresh()}
function nav(){const pages=state.role==='customer'?[['home','home',tr("Бас бет")],['orders','box',tr("Буйыртпаларым")],['profile','user',tr("Профиль")]]:[['home','grid',state.role==='admin'?tr("Басқарыў"):tr("Жеткизиўлер")],['orders','box',tr("Барлығы")],['profile','user',tr("Профиль")]];return pages.map(([page,ico,name])=>`<button class="navitem ${state.page===page?'active':''}" data-page="${page}">${icon(ico)}${name}</button>`).join('')}
function shell(content){return `<main class="shell"><header class="topbar">${brand}<nav class="desktop-nav" aria-label="${tr("Бас меню")}">${nav()}</nav><div class="topright"><span class="location">${icon('pin')}${tr("Нөкис")}</span><button class="avatar" data-page="profile" aria-label="${tr("Профиль")}">${esc((state.user.name||'A').slice(0,1))}</button></div></header>${state.demo?`<div class="demo"><span>${tr("Демо режим")} · ${tr("ҳақыйқый буйыртпа жиберилмейди")}</span><select id="demo-role" aria-label="${tr("Демо роли")}"><option value="customer" ${state.role==='customer'?'selected':''}>${tr("Қарыйдар")}</option><option value="admin" ${state.role==='admin'?'selected':''}>${tr("Админ")}</option><option value="courier" ${state.role==='courier'?'selected':''}>${tr("Курьер")}</option></select></div>`:state.roles.length>1?`<div class="filters">${state.roles.map(r=>`<button class="filter ${state.role===r?'active':''}" data-role="${r}">${{customer:tr("Қарыйдар"),admin:tr("Админ"),courier:tr("Курьер")}[r]}</button>`).join('')}</div>`:''}${state.page!=='home'?`<button class="secondary page-back" data-action="back">${icon('back')}${tr("Артқа")}</button>`:''}${state.error?`<div class="error" role="alert">${esc(state.error)}</div>`:''}${content}</main><nav class="bottomnav" aria-label="${tr("Бас меню")}">${nav()}</nav>`}
function render(){iconSerial=0;bottleSerial=0;let content;if(state.page==='home')content=state.role==='customer'?home():workspace();else if(state.page==='orders')content=ordersPage();else if(state.page==='checkout')content=checkoutPage();else if(state.page==='review')content=reviewPage();else if(state.page==='detail')content=detailPage();else content=profile();$('#app').innerHTML=shell(content);if(state.busy)document.querySelectorAll('button[data-mutate]').forEach(b=>b.disabled=true);if(tg?.BackButton){if(state.page!=='home')tg.BackButton.show();else tg.BackButton.hide()}}
function home(){const last=state.orders[0];return `<div class="home-content"><section class="welcome"><div><div class="eyebrow">${tr("Күниңиз жақсы өтсин")}</div><h1>${tr("Сәлем")}, ${esc(state.user.name.split(' ')[0]||tr("қонақ"))}!</h1></div><p class="sub">${tr("Таза суў")} — ${tr("жақсы күнниң басланыўы")}.</p></section><section class="hero"><div class="hero-copy"><div class="hero-wordmark">ARAL<br>SUWLARI<small>${tr("СУЎ ЖЕТКЕРИП БЕРИЎ ХЫЗМЕТИ")}</small></div><div class="season-label">${tr("Қысқы маўсым")} <span>2026 / 2027</span></div><span class="pill">${icon('truck')}${tr("Нөкис бойлап жеткизиў")}</span><h2>${tr("Таза суў")}.<br>${tr("Үйиңизге")}.</h2><p>${tr("Күнделикли тазалық ҳәм қолайлылық")}.<br>${tr("Суўыңызды бир неше басыўда буйыртың")}.</p></div><div class="hero-art"><img class="bottle" src="/assets/winter-village.webp" alt="Арал суўлары" width="780" height="1040"></div><div class="hero-badge">${icon('drop')}<div><strong>20 ${tr("литр")}</strong>${tr("Үйиңиз ушын қолайлы")}</div></div></section><div class="section-heading"><h2>${tr("Суў көлемин таңлаңыз")}</h2><span>${tr("Ҳәр күнге таза таңлаў")}</span></div>${volumePicker()}<div class="benefits"><div class="benefit"><span class="iconbox">${icon('drop')}</span><div><strong>${tr("Таза ишимлик суў")}</strong><p>${tr("Үйиңиз ҳәм офисиңиз ушын")}</p></div></div><div class="benefit"><span class="iconbox">${icon('clock')}</span><div><strong>${tr("Қолайлы ўақыт")}</strong><p>${tr("Жеткизиў ўақтын өзиңиз таңлаңыз")}</p></div></div><div class="benefit"><span class="iconbox">${icon('shield')}</span><div><strong>${tr("Бәршеси бақлаўда")}</strong><p>${tr("Буйыртпа жағдайын көрип барыңыз")}</p></div></div></div><button class="primary wide" data-action="checkout">${icon("box")}${tr("Буйыртпа бериў")}</button>${last?`<div class="section-heading"><h2>${tr("Соңғы буйыртпа")}</h2><button class="inline-button" data-page="orders">${tr("Барлығын көриў")}</button></div>${orderCard(last)}`:''}<p class="privacy">Mini App ${tr("арқалы алдын ала ақша алынбайды")}.</p></div>`}
function heading(title,sub=''){return `<div class="page-head"><div><h1 class="page-title">${title}</h1>${sub?`<p class="sub">${sub}</p>`:''}</div></div>`}
function steps(active){return `<div class="steps">${[tr("Суў таңлаў"),tr("Мәнзил ҳәм байланыс"),tr("Тастыйықлаў")].map((v,i)=>`<div class="step ${i<=active?'active':''}">${v}</div>`).join('')}</div>`}
function money(n){return Number(n).toLocaleString('ru-RU')+' '+tr("сум")}
function quote(){
    const count=state.handled+state.plain;
    const water=state.size*state.pricing.rate;
    const bottles=state.handled*state.pricing.bottles[1]+state.plain*state.pricing.bottles[2];
    return {water,bottles,total:water+bottles,pumps:Math.floor(((state.purchased||0)%5+count)/5)};
}
function bottleDescription(handled,plain){
    return [handled,plain].map((n,i)=>n?`${tr(state.bottles[i+1])} × ${n}`:'').filter(Boolean).join(' · ') || tr(state.bottles[0]);
}
function quantityRow(id,label,value,min,max,art,unit=''){
    return `<div class="product quantity-row">${art}<label for="${id}">${esc(label)}</label><div class="quantity-controls"><button type="button" class="secondary" data-step="-1" data-field="${id}" aria-label="${esc(label)} −">−</button><input type="number" id="${id}" aria-label="${esc(label+' '+unit)}" min="${min}" max="${max}" step="1" inputmode="numeric" value="${value}"><button type="button" class="secondary" data-step="1" data-field="${id}" aria-label="${esc(label)} +">+</button></div>${unit?`<small class="water-line">${unit} · <strong id="water-cost">${money(quote().water)}</strong></small>`:''}</div>`;
}
function volumePicker(){
    return `<div class="card form-stack water-picker"><div class="product-grid">
    ${quantityRow('water-liters',tr("Өз ыдысым / бос ыдысты алмастырыў"),state.size,20,999999,icon('drop'),tr("литр"))}
    ${['handled','plain'].map((key,i)=>quantityRow(key,tr("Жаңа ыдыс")+' · '+tr(state.bottles[i+1]),state[key],0,50000,`<img class="bottle" src="/assets/${i?'without':'with'}-handle.png" alt="">`)).join('')}
    </div><small>${tr("Ҳәр 5 жаңа ыдысқа 1 помпа саўға")}</small><div class="summary-line"><strong>${tr("Жәми")}</strong><strong id="price-preview" aria-live="polite">${money(quote().total)}</strong></div></div>`;
}
function cardDetails(){
    return `<div class="summary-line"><div><strong>${esc(state.card.number)}</strong><small> · ${esc(state.card.owner)}</small></div><button type="button" class="secondary" data-action="copy-card">${tr("Нусқалаў")}</button></div>`;
}
async function copyCard(){
    const digits=state.card.number.replace(/\s/g,'');
    try{await navigator.clipboard.writeText(digits)}
    catch{const el=document.createElement('textarea');el.value=digits;document.body.append(el);el.select();const ok=document.execCommand('copy');el.remove();if(!ok){toast(tr("Нусқалаў сәтсиз болды"));return}}
    toast(tr("Карта нөмири нусқаланды"));
}
function summary(){
    const q=quote();
    return `<div class="summary-line"><span>${state.size} ${tr("литр")} · ${tr("Баклашка саны")}: ${Math.max(Math.ceil(state.size/20),state.handled+state.plain)} · ${tr("Жәми")}</span><strong>${money(q.total)}</strong></div>
    ${q.bottles?`<details><summary>${tr("Баҳа есабы")}</summary><div class="summary-line"><span>${state.size} ${tr("литр")}</span><strong>${money(q.water)}</strong></div>
    <div class="summary-line"><span>${esc(bottleDescription(state.handled,state.plain))}</span><strong>${money(q.bottles)}</strong></div></details>`:''}
    ${q.pumps?`<p>🎁 ${tr("Помпа")} × ${q.pumps}</p>`:''}
    ${state.form.payment==='card'?cardDetails():''}`;
}
function checkoutPage(){return `${heading(tr("Қай жерге жеткизейик?"),tr("Мәнзилиңизди ҳәм байланыс мағлыўматларын киргизиң."))}${steps(1)}<div class="checkout-grid"><form id="checkout-form" class="card form-stack"><div class="form-row"><label>${tr("Атыңыз")}<input name="name" autocomplete="name" required minlength="2" maxlength="120" value="${esc(state.form.name)}" placeholder="${tr("Атыңызды жазыңыз")}"></label><label>${tr("Телефон нөмири")}<input name="phone" type="tel" autocomplete="tel" required minlength="9" maxlength="25" value="${esc(state.form.phone)}" placeholder="+998 90 123 45 67"></label></div><label>${tr("Жеткизиў мәнзили")}<textarea name="address" autocomplete="street-address" ${state.form.latitude===null?'required minlength="5"':''} maxlength="500" placeholder="${tr("Көше")}, ${tr("үй")}, ${tr("квартира")}, ${tr("бағдар")}…">${esc(state.form.address)}</textarea></label><small class="sub">© OpenStreetMap contributors · Photon</small><button type="button" class="secondary" data-action="location">${icon('pin')}${state.form.latitude!==null?tr("Локация қосылды"):tr("Локациямды қосыў")}</button><p class="sub">${state.form.latitude!==null?tr("Локация сақланды. Мәнзилди жазыў шәрт емес."):tr("Көше ҳәм үй нөмирин жазыў жеткиликли")}</p><div class="form-row"><label>${tr("Жеткизиў ўақты")}<select name="slot">${Object.entries(state.slots).map(([k,v])=>`<option value="${k}" ${state.form.slot===k?'selected':''}>${esc(tr(v))}</option>`).join('')}</select></label><label>${tr("Төлем усылы")}<select name="payment"><option value="cash" ${state.form.payment==='cash'?'selected':''}>${tr("Нақ пул")}</option><option value="card" ${state.form.payment==='card'?'selected':''}>${tr("Карта арқалы")}</option></select></label></div><button type="submit" class="primary wide">${tr("Буйыртпаны тексериў")}</button></form><aside class="card summary-card">${summary()}<div class="separator"></div><div class="benefit"><span class="iconbox">${icon('shield')}</span><div><strong>${tr("Мағлыўматларыңыз қорғалған")}</strong><p>${tr("Тек буйыртпаны жеткизиў ушын қолланылады")}.</p></div></div></aside></div>`}
function reviewPage(){return `<div class="review">${heading(tr("Буйыртпаны тексериңиз"))}${steps(2)}<div class="card">${summary()}${[[tr("Қарыйдар"),state.form.name],[tr("Телефон"),state.form.phone],[tr("Мәнзил"),state.form.address],[tr("Ўақыт"),tr(state.slots[state.form.slot])],[tr("Ыдыс"),bottleDescription(state.handled,state.plain)]].map(([k,v])=>`<div class="summary-line"><span>${k}</span><strong>${esc(v)}</strong></div>`).join('')}<div class="separator"></div><div class="note">${tr("Төлем автомат түрде алынбайды")}.</div><button class="primary wide" data-action="submit-order" data-mutate>${icon('check')}${state.busy?tr("Жиберилмекте…"):tr("Буйыртпаны тастыйықлаў")}</button><button class="inline-button wide" data-action="back">${tr("Мағлыўматларды өзгертиў")}</button></div></div>`}
function orderCard(o){return `<article class="card"><div class="order-head"><div><h3>${tr("Буйыртпа")} #${o.id}</h3><p class="sub">${date(o.created_at)}</p></div><span class="badge ${o.state}">${stateNames[o.state]}</span></div><div class="order-body">${bottle()}<div class="order-meta"><strong>${esc(o.liters||'—')} ${tr("литр")} · Арал суўлары</strong><p>${esc(state.role==='customer'?o.delivery_address:o.full_name)}</p>${state.role!=='customer'?`<p>${esc(o.delivery_address)}</p>`:''}</div></div>${deliveryProgress(o)}<div class="order-actions"><button class="secondary" data-detail="${o.id}">${tr("Толығырақ")}</button>${state.role==='customer'?`<button class="inline-button" data-repeat="${o.id}">${icon('refresh')}${tr("Қайта буйыртыў")}</button>${actions(o)}`:actions(o)}</div></article>`}
function actions(o){
if(o.state==='cancelled')return state.page==='detail'?'':esc(o.reason);
const cancel=!['delivered','cancelled'].includes(o.state)?`<button class="secondary" data-order="${o.id}" data-do="cancel">${tr("Бийкар етиў")}</button>`:'';
if(state.role==='admin'){
 const assign=!o.courier_id&&state.page==='detail'?`<select id="courier-${o.id}" aria-label="${tr("Курьерди таңлаў")}"><option value="">${tr("Курьерди таңлаңыз")}</option>${state.couriers.slice().sort((a,b)=>distanceKm(o,a)-distanceKm(o,b)).map(c=>`<option value="${c.user_id}" ${c.user_id===o.nominee?'selected':''}>${esc(c.name)}${distanceLabel(o,c)}</option>`).join('')}</select><button class="secondary" data-order="${o.id}" data-do="assign">${tr("Бириктириў")}</button>`:'';
 return assign+cancel;
}

if(state.role==='courier'){const skip=['pending','accepted'].includes(o.state)?`<button class="secondary" data-order="${o.id}" data-do="skip" data-mutate>${tr("Өткизип жибериў")}</button>`:'';const next={pending:['accept',tr('Қабыл етиў')],accepted:['accept',tr('Қабыл етиў')],assigned:['depart',tr("Жолға шығыў")],en_route:['arrive',tr("Мәнзилге жеттим")],arrived:['deliver',tr("Суўды тапсырдым")]}[o.state];return `${next?`<button class="primary" data-order="${o.id}" data-do="${next[0]}" data-mutate>${next[1]}</button>`:''}${skip}${o.courier_id===state.user.id||o.nominee===state.user.id?cancel:''}${o.phone?`<a class="secondary" href="tel:${esc(o.phone)}">${icon("phone")}${tr("Қоңыраў")}</a>`:''}${o.latitude!=null||o.delivery_address?mapLink(o):''}${o.state==="en_route"&&!liveSharing(o)?livePrompt():''}`}
return cancel}
function paymentButton(o){return o.payment_method==='card'&&!o.payment_verified_by?`<button class="secondary" data-order="${o.id}" data-do="payment" data-mutate>${tr("Төлемди тастыйықлаў")}</button>`:''}
function distanceKm(o,c){
    if(o.latitude==null||c.lat==null)return Infinity;
    const rad=Math.PI/180;
    const a=Math.sin((c.lat-o.latitude)*rad/2)**2+Math.cos(o.latitude*rad)*Math.cos(c.lat*rad)*Math.sin((c.lon-o.longitude)*rad/2)**2;
    return 12742*Math.asin(Math.sqrt(Math.min(1,a)));
}
function distanceLabel(o,c){
    const km=distanceKm(o,c);return Number.isFinite(km)?' · '+km.toFixed(1)+' км':'';
}
function mapSvg(pins){
    if(!pins.length)return tr("Локация жоқ");
    const pts=pins.map(p=>({...p,x:(p.lon+180)/360,y:(1-Math.asinh(Math.tan(Math.max(-85,Math.min(85,p.lat))*Math.PI/180))/Math.PI)/2}));
    const xs=pts.map(p=>p.x),ys=pts.map(p=>p.y);
    const x0=Math.min(...xs),x1=Math.max(...xs),y0=Math.min(...ys),y1=Math.max(...ys);
    const z=Math.max(0,Math.min(16,Math.floor(Math.log2(Math.min(240/Math.max(1e-9,x1-x0),140/Math.max(1e-9,y1-y0))/256))));
    const n=2**z,w=n*256,left=(x0+x1)*w/2-180,top=(y0+y1)*w/2-110;
    let tiles='';
    for(let x=Math.floor(left/256);x<=Math.floor((left+360)/256);x++)for(let y=Math.max(0,Math.floor(top/256));y<=Math.min(n-1,Math.floor((top+220)/256));y++){
      tiles+=`<image x="${x*256-left}" y="${y*256-top}" width="256" height="256" href="https://tile.openstreetmap.org/${z}/${(x%n+n)%n}/${y}.png"/>`;
    }
    const marks=pts.map(p=>`<g transform="translate(${p.x*w-left} ${p.y*w-top})"><circle r="6" fill="${p.color}" stroke="white"/><text y="-10" text-anchor="middle" font-size="12" stroke="white" stroke-width="3" paint-order="stroke">${esc(p.label)}</text></g>`).join('');
    return `<svg viewBox="0 0 360 220" width="100%" aria-label="${tr('Карта')}">${tiles}${marks}</svg><small>© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a></small>`;
}
function dispatchMap(o){
    const pins=state.couriers.filter(c=>c.lat!=null).map(c=>({lat:c.lat,lon:c.lon,label:c.name,color:'#0963ce'}));
    if(o.latitude!=null)pins.unshift({lat:o.latitude,lon:o.longitude,label:'#'+o.id+' · '+o.liters+' '+tr('литр'),color:'#ba371c'});
    return mapSvg(pins);
}
function liveSharing(o){return !o.tracking_stopped && o.live_until>Date.now()/1000}
function livePrompt(){
    const label=locale==='ru'?'Поделиться геопозицией в Telegram':'Telegram-да жанлы локацияны бөлисиў';
    const help=locale==='ru'?'В чате бота нажмите 📎 → Геопозиция → Транслировать геопозицию.':'Бот чатында 📎 → Локация → Жанлы локацияны бөлисиў түймесин басың.';
    return `<div><p class="sub">${help}</p><button class="secondary" data-action="close">${icon('pin')}${label}</button></div>`;
}
function customerTrackingMap(o){
    const point=o.courier_latitude!=null&&o.courier_longitude!=null;
    if(!point)return `<section class="tracking-map"><strong>${icon('truck')}${tr("Курьер локациясы")}</strong><p class="sub">${tr("Курьер локациясы күтилип атыр.")}</p></section>`;
    const stale=!liveSharing(o)||!o.courier_updated_at||Date.now()/1000-o.courier_updated_at>120;
    const pins=[{lat:o.courier_latitude,lon:o.courier_longitude,label:tr("Курьер"),color:'#0963ce'}];
    if(o.latitude!=null&&o.longitude!=null)pins.push({lat:o.latitude,lon:o.longitude,label:tr("Мәнзил"),color:'#ba371c'});
    return `<section class="tracking-map"><strong>${icon('truck')}${tr("Курьер локациясы")}</strong><p class="sub">${stale?tr("Курьер локациясы ескирди."):tr("Курьер локациясы жаңаланып тур.")}</p>${mapSvg(pins)}<small>${tr("Карта автомат түрде 15 секунд сайын жаңаланады.")}</small></section>`;
}
function mapLink(o){
    const point=o.latitude!=null && o.longitude!=null;
    const address=encodeURIComponent((o.delivery_address||'')+', Nukus');
    const google=point?`https://www.google.com/maps/dir/?api=1&destination=${o.latitude},${o.longitude}`:`https://www.google.com/maps/search/?api=1&query=${address}`;
    const yandex=point?`https://yandex.uz/maps/?rtext=~${o.latitude},${o.longitude}&rtt=auto`:`https://yandex.uz/maps/?text=${address}`;
    return [[google,'Google Maps'],[yandex,'Yandex Maps']].map(([url,name])=>`<a class="secondary" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${icon('pin')}${name}</a>`).join('');
}
function date(seconds){return new Intl.DateTimeFormat('ru-RU',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit',timeZone:'Asia/Samarkand'}).format(new Date(seconds*1000))}
function ordersPage(){let orders=state.orders.filter(o=>state.filter==='all'||(state.filter==='active'?!['delivered','cancelled'].includes(o.state):o.state===state.filter));if(state.search)orders=orders.filter(o=>(o.id+' '+o.full_name+' '+o.delivery_address).toLowerCase().includes(state.search.toLowerCase()));return `<div class="welcome"><div><div class="eyebrow">${state.role==='customer'?tr("Сиздиң буйыртпаларыңыз"):tr("Жумыс кеңислиги")}</div><h1>${state.role==='customer'?tr("Буйыртпаларым"):tr("Буйыртпалар")}</h1><p class="sub">${tr("Соңғы")} 100 ${tr("буйыртпа")} · ${tr("жағдайы автомат жаңаланады")}</p></div><button class="secondary" data-action="refresh">${icon('refresh')}${tr("Жаңалаў")}</button></div><div class="filters">${[['all',tr("Барлығы")],['active',tr("Белсенди")],['pending',tr("Жаңа")],['delivered',tr("Тапсырылды")]].map(([v,t])=>`<button class="filter ${state.filter===v?'active':''}" data-filter="${v}">${t}</button>`).join('')}</div>${state.role==='admin'?`<input class="search" id="order-search" type="search" placeholder="${tr("Буйыртпа")} №, ${tr("қарыйдар ямаса мәнзил")}" value="${esc(state.search)}">`:''}<div class="order-list orders-columns">${orders.length?orders.map(orderCard).join(''):empty(tr("Буйыртпа табылмады"),tr("Жаңа буйыртпа бергенде, оның жағдайы усы жерде көринеди."))}</div>`}
function empty(title,subtitle){return `<div class="card empty"><span class="iconbox">${icon('box')}</span><h2>${title}</h2><p>${subtitle}</p><button class="primary" data-page="home">${tr("Бас бетке")}</button></div>`}
function workspace(){const active=state.orders.filter(o=>!['delivered','cancelled'].includes(o.state));const pending=state.orders.filter(o=>o.state==='pending');const done=state.orders.filter(o=>o.state==='delivered');return `<section class="welcome"><div><div class="eyebrow">${state.role==='admin'?tr("АДМИН ПАНЕЛИ"):tr("КУРЬЕР КАБИНЕТИ")}</div><h1>${state.role==='admin'?tr("Бәршеси бақлаўда."):tr("Қолайлы жеткизиў.")}</h1><p class="sub">${state.role==='admin'?tr("Буйыртпаларды қабыл етиң ҳәм жеткизиўди басқарың."):tr("Сизге бириктирилген буйыртпалар ҳәм мәнзиллер.")}</p></div><button class="secondary" data-action="refresh" aria-label="${tr("Жаңалаў")}">${icon('refresh')}</button></section><div class="stats"><div class="stat"><span>${state.role==='admin'?tr("Жаңа буйыртпа"):tr("Белсенди жеткизиў")}</span><strong>${state.role==='admin'?pending.length:active.length}</strong><small>${tr("Ҳәзирги жағдай")}</small></div><div class="stat"><span>${tr("Жолда")}</span><strong>${state.orders.filter(o=>['assigned','en_route'].includes(o.state)).length}</strong><small>${tr("Жеткизиў барысы")}</small></div><div class="stat"><span>${tr("Тапсырылды")}</span><strong>${done.length}</strong><small>${tr("Соңғы")} 100 ${tr("буйыртпада")}</small></div></div><div class="section-heading"><h2>${state.role==='admin'?tr("Дыққат талап етеди"):tr("Мениң жеткизиўлерим")}</h2><button class="inline-button" data-page="orders">${tr("Барлығын көриў")}</button></div><div class="order-list orders-columns">${active.length?active.map(orderCard).join(''):empty(tr("Белсенди буйыртпа жоқ"),tr("Жаңа буйыртпалар келгенде усы жерде көринеди."))}</div>${state.role==='admin'?`<div class="section-heading"><h2>${tr("Жеткизиўшилер")}</h2><span>${state.couriers.length} ${tr("курьер")}</span></div><div class="contact-grid">${state.couriers.map(c=>`<div class="contact-link"><span class="iconbox">${icon('truck')}</span><div><strong>${esc(c.name)}</strong><p class="sub">ID ${c.user_id}</p></div></div>`).join('')||`<p class="sub">${tr("Курьерди боттағы /kuryer_qoshish буйрығы менен қосыңыз.")}</p>`}</div>`:''}`}
function detailPage(){
const o=state.orders.find(o=>o.id===state.detail);
if(!o)return empty(tr("Буйыртпа табылмады"),tr("Дизимди жаңалап көриңиз."));
const current=stateOrder.indexOf(o.state),times=[o.created_at,o.accepted_at,o.assigned_at,null,o.arrived_at,o.delivered_at];
const lines=[[tr("Қарыйдар"),o.full_name],[tr("Телефон"),o.phone],[tr("Мәнзил"),o.delivery_address],[tr("Ўақыт"),tr(state.slots[o.slot]||o.slot||'Ҳәзир')],[tr("Курьер"),o.courier_name||tr("Ҳәзирше белгиленбеген")],[tr("Төлем"),o.payment_method==='card'?(o.payment_verified_by?tr("Карта · тастыйықланды"):tr("Карта · тастыйықлаў күтилип атыр")):tr("Нақ пул")]];
if(o.total_bottles) lines.push([tr("Баклашка саны"),o.total_bottles],[tr("Жаңа ыдыс саны"),o.bottle_count]);
return `${heading(tr("Буйыртпа #")+o.id,tr("Жеткизиў барысын усы жерден бақлаңыз."))}<div class="checkout-grid"><div class="card"><div class="order-head"><h3>${tr("Буйыртпа жағдайы")}</h3><span class="badge ${o.state}">${stateNames[o.state]}</span></div><div class="timeline">${o.reason?`<strong>${stateNames.cancelled}</strong>`:stateOrder.map((key,i)=>`<div class="timeline-item ${i<=current?'done':''} ${i===current?'current':''}" ${i===current?'aria-current="step"':''}><span class="point"></span><div><strong>${stateNames[key]}</strong><p>${times[i]?date(times[i]):i<=current?tr("Тастыйықланды"):tr("Күтилмекте")}</p></div></div>`).join('')}</div></div><div class="card"><div class="summary-product">${bottle()}<div><h3>${esc(o.liters)} ${tr("литр")}</h3><p class="sub">${esc(o.handled_count==null?tr(o.water_option):bottleDescription(o.handled_count,o.bottle_count-o.handled_count))}</p></div></div>${state.role==='customer'&&o.courier_id?customerTrackingMap(o):''}${lines.map(([k,v])=>`<div class="summary-line"><span>${k}</span><strong>${esc(v)}</strong></div>`).join('')}${o.water_cost!==null?`<div class="summary-line"><span>${tr("Жәми сумма")}</span><strong>${money(o.water_cost+o.bottle_cost)}</strong></div>`:''}${o.pumps?`<p>🎁 ${tr("Помпа")} × ${o.pumps}</p>`:''}${o.reason?`<p>${tr("Бийкар етиў себеби")}: ${esc(o.reason)}</p>`:''}${state.role==='customer'&&o.payment_method==='card'&&o.state!=='cancelled'?cardDetails()+(o.payment_verified_by?'':`<p>${tr("Чекти ботқа жибериң. Сүўрет астына жазың")} <strong>#${o.id}</strong></p><button class="secondary" data-action="close">${tr("Артқа")}</button>`):''}${state.role==='admin'?dispatchMap(o):''}<div class="order-actions">${state.role==='customer'?`<button class="secondary" data-repeat="${o.id}">${icon('refresh')}${tr("Қайта буйыртыў")}</button>${actions(o)}`:`<a class="secondary" href="tel:${esc(o.phone)}">${icon('phone')}${tr("Қоңыраў")}</a>${actions(o)}`}</div></div></div>`
}
function profile(){return `${heading(tr("Мениң профилим"))}<div class="checkout-grid"><div class="card"><div class="summary-product"><span class="avatar">${esc(state.user.name.slice(0,1)||'A')}</span><div><h3>${esc(state.user.name)}</h3><p class="sub">Telegram ID: ${state.user.id}</p></div></div><div class="summary-line"><span>${tr("Телефон")}</span><strong>${esc(state.user.phone||tr("Буйыртпа бергенде толтырылады"))}</strong></div><div class="summary-line"><span>${tr("Роль")}</span><strong>${{customer:tr("Қарыйдар"),admin:tr("Админ"),courier:tr("Курьер")}[state.role]}</strong></div><div class="summary-line"><span>${tr("Тил")}</span><strong>${tr("Қарақалпақша")}</strong></div><p class="privacy">${tr("Мәнзил ҳәм телефон тек буйыртпаны орынлаў ушын админге ҳәм бириктирилген курьерге көрсетиледи")}.</p></div><div class="card"><span class="iconbox">${icon('headset')}</span><h2 class="section-heading">${tr("Жәрдем керек пе")}?</h2><p class="support-links">${tr("Техникалық жәрдем")} · <a href="https://t.me/bolatbekdev">@bolatbekdev</a><br>${tr("Телефон")} · <a href="tel:+998907068505">+998907068505</a></p><p class="sub">${tr("Ботқа қайтып")}, ${tr("операторға хабарыңызды жибериң")}. ${tr("Буйыртпа нөмирин көрсетсеңиз")}, ${tr("тезирек жәрдем бере аламыз")}.</p><button class="secondary wide" data-action="close">${locale==="ru"?"Вернуться в Telegram":"Telegram "+tr("ботына қайтыў")}</button><div class="separator"></div><h3>Арал суўлары</h3><p class="sub">${tr("Нөкис қаласында үй ҳәм офис ушын ишимлик суў жеткизиў")}.</p></div></div>`}
async function mutate(fn){if(state.busy)return;state.busy=true;state.error='';render();try{await fn()}catch(e){state.error=tr(e.message);toast(e.message)}finally{state.busy=false;render()}}
const pagesVisited=[];
function navigate(page,remember=true){if(state.role!=='customer'&&['checkout','review'].includes(page))return;if(page==='home')pagesVisited.length=0;else if(remember&&page!==state.page)pagesVisited.push({page:state.page,detail:state.detail});state.page=page;state.error='';render();window.scrollTo(0,0);if(tg?.HapticFeedback)tg.HapticFeedback.selectionChanged()}
function back(){if(state.busy)return;const previous=pagesVisited.pop();if(previous)state.detail=previous.detail;navigate(previous?.page||'home',false)}
function cancellationReason(id){
    const dialog=document.createElement('dialog');
    dialog.className='cancel-dialog';
    dialog.innerHTML=`<form><label>${tr("Бийкар етиў себеби")} · #${id}<textarea required maxlength="500" rows="3"></textarea></label><div class="order-actions"><button type="button" class="secondary">${tr("Артқа")}</button><button type="submit" class="primary" disabled>${tr("Бийкар етиў")}</button></div></form>`;
    document.body.append(dialog);
    const field=dialog.querySelector('textarea');
    const submit=dialog.querySelector('[type=submit]');
    field.oninput=()=>{submit.disabled=!field.value.trim()};
    dialog.querySelector('[type=button]').onclick=()=>dialog.close();
    dialog.querySelector('form').onsubmit=e=>{e.preventDefault();if(field.value.trim())dialog.close(field.value.trim())};
    return new Promise(resolve=>{
        dialog.onclose=()=>{dialog.remove();resolve(dialog.returnValue)};
        dialog.showModal();
        field.focus();
    });
}
document.addEventListener('click',async e=>{const b=e.target.closest('button');if(!b||b.disabled)return;
if(b.dataset.step){
    const field=document.getElementById(b.dataset.field);
    const step=field.id==='water-liters'?20:1;
    field.value=Math.min(Number(field.max),Math.max(Number(field.min),Math.trunc(Number(field.value))+Number(b.dataset.step)*step));
    field.dispatchEvent(new Event('input',{bubbles:true}));return;
}
if(b.dataset.page){navigate(b.dataset.page);return}
if(b.dataset.filter){state.filter=b.dataset.filter;render();return}
if(b.dataset.detail){state.detail=Number(b.dataset.detail);navigate('detail');return}
if(b.dataset.repeat){const o=state.orders.find(x=>x.id===Number(b.dataset.repeat));const liters=Number(o.liters);state.size=Math.max(20,Math.ceil(liters));state.handled=state.plain=0;state.form={...state.form,name:o.full_name,phone:o.phone,address:o.delivery_address,latitude:o.latitude,longitude:o.longitude,slot:Object.hasOwn(state.slots,o.slot)?o.slot:'now',payment:o.payment_method||'cash',bottle:0};state.requestId=crypto.randomUUID();navigate('checkout');return}
if(b.dataset.role){if(state.busy)return;state.role=b.dataset.role;state.orders=[];state.couriers=[];pagesVisited.length=0;state.page='home';await mutate(refresh);return}
if(b.dataset.do){const action=b.dataset.do,oid=Number(b.dataset.order);let body={};if(action==='cancel'){const reason=await cancellationReason(oid);if(!reason?.trim())return;body.reason=reason.trim()}if(action==='assign'){body.courier_id=Number($('#courier-'+oid)?.value);if(!body.courier_id){toast(tr("Курьерди таңлаңыз."));return}}if(['deliver','payment'].includes(action)&&!confirm(action==='deliver'?tr("Суў қарыйдарға тапсырылды ма?"):tr("Картаға ақша түскенин тастыйықлайсыз ба?")))return;await mutate(async()=>{await api(`/orders/${oid}/${action}`,body);await refresh();toast(tr("Өзгерис сақланды."))});return}
switch(b.dataset.action){case'reload':location.reload();break;case'back':back();break;case'copy-card':await copyCard();break;case'checkout':if(!Number.isInteger(state.size)||state.size<20||state.size>999999||![state.handled,state.plain].every(n=>Number.isInteger(n)&&n>=0)||state.handled+state.plain>50000){toast(tr('Суў көлемин ҳәм санын тексериңиз.'));break}navigate('checkout');if(state.form.latitude===null)locate();break;case'refresh':await mutate(async()=>{await refresh();toast(tr('Жаңаланды.'))});break;case'close':if(tg?.initData)tg.close();else toast(tr("Telegram ишинде ботқа қайтыўға болады."));break;case'location':locate();break;case'submit-order':await mutate(async()=>{const result=await api('/orders',{...state.form,liters:state.size,quantity:1,new_bottles:[state.handled,state.plain],request_id:state.requestId});state.handled=state.plain=0;pagesVisited.length=0;pagesVisited.push({page:'orders',detail:null});state.detail=result.id;state.page='detail';await refresh();state.requestId=crypto.randomUUID();toast(tr("Буйыртпаңыз қабыл етилди!"));tg?.HapticFeedback?.notificationOccurred('success')});break}});
document.addEventListener('input',e=>{
if(['water-liters','handled','plain'].includes(e.target.id)){
    if(e.target.id==='water-liters') state.size=Number(e.target.value);
    else state[e.target.id]=Number(e.target.value);
    $('#water-cost').textContent=money(quote().water);
    state.requestId=crypto.randomUUID();$('#price-preview').textContent=money(quote().total);return;
}
if(e.target.name&&Object.hasOwn(state.form,e.target.name)){if(e.target.name==='address'&&e.target.value.trim()){state.form.latitude=null;state.form.longitude=null;e.target.required=true;e.target.minLength=5}state.form[e.target.name]=e.target.name==='bottle'?Number(e.target.value):e.target.value;state.requestId=crypto.randomUUID()} });
document.addEventListener('change',async e=>{if(e.target.name==='payment'){state.form.payment=e.target.value;render();return}if(e.target.id==='demo-role'){if(state.busy)return;state.role=e.target.value;state.orders=[];state.couriers=[];pagesVisited.length=0;state.page='home';state.filter='all';await mutate(identify)}if(e.target.id==='order-search'){state.search=e.target.value;render()}});
document.addEventListener('submit',e=>{if(e.target.id==='checkout-form'){e.preventDefault();if(e.target.reportValidity())navigate('review')}});
function locate(){
    if(!navigator.geolocation){toast("Локация қоллап-қуўатланбайды. Мәнзилди қол менен жазыңыз.");return}
    const previous=state.form.address;
    toast("Локация анықланбақта…");
    navigator.geolocation.getCurrentPosition(async p=>{
        if(state.page!=='checkout'||state.form.address!==previous)return;
        const {latitude,longitude}=p.coords;
        state.form.latitude=latitude;
        state.form.longitude=longitude;
        state.form.address=latitude.toFixed(6)+", "+longitude.toFixed(6);
        state.requestId=crypto.randomUUID();
        render();
        toast("Локация сақланды. Мәнзилди жазыў шәрт емес.");
        const pin=state.form.address;
        try{
            const place=await api('/location',{latitude,longitude});
            if(state.page==='checkout' && state.form.address===pin && place.address && !place.address.startsWith('Картадағы орын:')){
                state.form.address=place.address;render();
            }
        }catch{/* Coordinates are sufficient for delivery. */}
    },()=>toast("Телефонда локацияны қосып, рухсат бериң. Мәнзилди қол менен де жазыўға болады."),{enableHighAccuracy:true,timeout:15000,maximumAge:30000});
}

if(tg){tg.ready();tg.expand();tg.setHeaderColor?.('#061b30');tg.setBackgroundColor?.('#061b30');tg.BackButton?.onClick(back)}
setInterval(async()=>{if(!state.busy&&(['orders','detail'].includes(state.page)||(state.page==='home'&&state.role!=='customer'))&&!document.hidden&&!document.activeElement?.matches('input,select,textarea')){try{await refresh();render()}catch(e){state.error=tr(e.message);render()}}},15000);
boot();
