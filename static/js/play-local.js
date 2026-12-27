(() => {
  'use strict';
  const dialog = document.querySelector('#modal');
  const title = document.querySelector('#modalTitle');
  const pin = document.querySelector('[data-pin-panel]');
  const comingSoon = document.querySelector('[data-coming-soon-panel]');
  let opener;

  function open(type, trigger) {
    if(type === 'quiz') {
      if(typeof window.opcQuizOpen === 'function') window.opcQuizOpen(trigger);
      else if(trigger.dataset.quizLoginUrl) location.assign(trigger.dataset.quizLoginUrl);
      return;
    }
    opener = trigger;
    pin.hidden = type !== 'pin';
    comingSoon.hidden = type === 'pin';
    title.textContent = type === 'pin' ? 'Choose your neighbourhood' : 'Coming soon';
    if (type !== 'pin') comingSoon.querySelector('[data-coming-soon-copy]').textContent = 'Puzzles are coming soon. Stay tuned!';
    dialog.showModal();
  }
  document.querySelectorAll('[data-open]').forEach(button => button.addEventListener('click', () => open(button.dataset.open, button)));
  document.querySelector('.close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', event => {if (event.target === dialog) {const box=dialog.getBoundingClientRect();if(event.clientX<box.left||event.clientX>box.right||event.clientY<box.top||event.clientY>box.bottom)dialog.close();}});
  dialog.addEventListener('close', () => {if(opener)opener.focus();});
  document.querySelector('[data-close-dialog]').addEventListener('click', () => dialog.close());
  if(new URLSearchParams(location.search).get('pincode')==='600073')document.querySelector('#pinLabel').textContent='600073';
  if(new URLSearchParams(location.search).get('quiz')==='1' && typeof window.opcQuizOpen === 'function')open('quiz',document.querySelector('[data-open="quiz"]'));
  const links = [...document.querySelectorAll('[data-nav]')];
  let scheduled = false;
  function activeNav() {
    let section = 'home';
    ['play', 'offers', 'business'].forEach(id => {if(document.getElementById(id).getBoundingClientRect().top<180)section=id;});
    if(scrollY+innerHeight>=document.documentElement.scrollHeight-20&&scrollY>50)section='business';
    links.forEach(link => {const active=link.dataset.nav===section;link.classList.toggle('active',active);if(active)link.setAttribute('aria-current','location');else link.removeAttribute('aria-current');});
    scheduled = false;
  }
  addEventListener('scroll',()=>{if(!scheduled){scheduled=true;requestAnimationFrame(activeNav);}}, {passive:true});
  activeNav();
})();
