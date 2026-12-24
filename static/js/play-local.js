(() => {
  'use strict';
  const dialog = document.querySelector('#modal');
  const title = document.querySelector('#modalTitle');
  const pin = document.querySelector('[data-pin-panel]');
  const puzzle = document.querySelector('[data-puzzle-panel]');
  let opener;
  function resetPuzzle() {
    puzzle.querySelectorAll('[data-answer]').forEach(button => {button.disabled = false; button.classList.remove('correct', 'wrong');});
    puzzle.querySelector('.feedback').textContent = '';
  }
  function open(type, trigger) {
    opener = trigger;
    pin.hidden = type !== 'pin';
    puzzle.hidden = type !== 'puzzle';
    title.textContent = type === 'pin' ? 'Choose your neighbourhood' : 'Puzzle Challenge';
    if (type === 'puzzle') resetPuzzle();
    dialog.showModal();
  }
  document.querySelectorAll('[data-open]').forEach(button => button.addEventListener('click', () => open(button.dataset.open, button)));
  document.querySelector('.close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', event => {if (event.target === dialog) {const box=dialog.getBoundingClientRect();if(event.clientX<box.left||event.clientX>box.right||event.clientY<box.top||event.clientY>box.bottom)dialog.close();}});
  dialog.addEventListener('close', () => {if(opener)opener.focus();});
  puzzle.querySelectorAll('[data-answer]').forEach(button => button.addEventListener('click', () => {
    const correct = button.dataset.answer === '32';
    button.classList.add(correct ? 'correct' : 'wrong');
    puzzle.querySelector('.feedback').textContent = correct ? 'Correct! Each number doubles. Your hunt points are unchanged.' : 'Not quite. Try another answer.';
    if(correct)puzzle.querySelectorAll('[data-answer]').forEach(answer => {answer.disabled=true;});
  }));
  document.querySelector('[data-retry-puzzle]').addEventListener('click', resetPuzzle);
  if(new URLSearchParams(location.search).get('pincode')==='600073')document.querySelector('#pinLabel').textContent='600073';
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
