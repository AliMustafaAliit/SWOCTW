// ==== عناصر الواجهة ====
const vectorFile = document.getElementById('vectorFile');
const bwMode = document.getElementById('bwMode');
const whitenessLevel = document.getElementById('whitenessLevel');
const calculateBtn = document.getElementById('calculateBtn');
const loadingMessage = document.getElementById('loadingMessage');
const convertedImage = document.getElementById('convertedImage');

const imgSize = document.getElementById('imgSize');
const blackArea = document.getElementById('blackArea');
const whitenessUsed = document.getElementById('whitenessUsed');

const areaMm2 = document.getElementById('areaMm2');
const areaCm2 = document.getElementById('areaCm2');

const materialPreset = document.getElementById('materialPreset');
const materialNote = document.getElementById('materialNote');
const targetWeight = document.getElementById('targetWeight');
const thicknessOut = document.getElementById('thicknessOut');
const targetThickness = document.getElementById('targetThickness');
const weightOut = document.getElementById('weightOut');
const calcBtn = document.getElementById('calcBtn');

// ==== مساعدات ====
function clampWhiteness(x) {
  x = Number(x);
  if (!Number.isFinite(x)) return 128;
  if (x < 1) return 1;
  if (x > 128) return 128;
  return Math.trunc(x);
}
function showLoading(show) {
  if (!loadingMessage) return;
  loadingMessage.classList.toggle('hidden', !show);
}

// كثافة تقريبية لذهب 21k (غ/سم³). عدّلها إذا لزم.
const DENSITY_21K = 17.5;

// حسابات وزن/سُمك
function updateFromWeight() {
  if (!areaCm2 || !thicknessOut) return;
  const A = Number(areaCm2.value);
  const W = Number(targetWeight.value);
  if (!Number.isFinite(A) || !Number.isFinite(W) || A <= 0) {
    thicknessOut.value = '';
    return;
  }
  // T(mm) = W(g) / (ρ(g/cm3) * A(cm2)) * 10
  const Tmm = (W / (DENSITY_21K * A)) * 10.0;
  thicknessOut.value = Tmm.toFixed(3);
}
function updateFromThickness() {
  if (!areaCm2 || !weightOut) return;
  const A = Number(areaCm2.value);
  const Tmm = Number(targetThickness.value);
  if (!Number.isFinite(A) || !Number.isFinite(Tmm) || A <= 0) {
    weightOut.value = '';
    return;
  }
  // W(g) = ρ(g/cm3) * A(cm2) * (T(mm)/10)
  const W = DENSITY_21K * A * (Tmm / 10.0);
  weightOut.value = W.toFixed(3);
}

// ملاحظة المعدن
if (materialNote) {
  materialNote.textContent = 'كثافة تقريبية للذهب 21k ≈ ' + DENSITY_21K + ' غ/سم³';
}

// أزرار الحساب الفيزيائي
if (calcBtn) {
  calcBtn.addEventListener('click', function () {
    updateFromWeight();
    updateFromThickness();
  });
}
if (targetWeight) targetWeight.addEventListener('input', updateFromWeight);
if (targetThickness) targetThickness.addEventListener('input', updateFromThickness);

// ==== استدعاء الباكند لحساب المساحة ====
async function calculateArea() {
  const file = vectorFile?.files?.[0];
  if (!file) {
    alert('الرجاء اختيار ملف AI/EPS أولاً.');
    return;
  }

  const wl = clampWhiteness(whitenessLevel?.value ?? 128);
  const black_on_white = (bwMode?.value ?? '1'); // "1" = أسود على أبيض, "0" = أبيض على أسود

  const fd = new FormData();
  fd.append('file', file);
  fd.append('whiteness_level', String(wl));
  fd.append('black_on_white', black_on_white);
  fd.append('count_mode', 'black'); // نحسب مساحة الحبر (سوداء)

  showLoading(true);
  calculateBtn?.setAttribute('disabled', 'disabled');
  try {
    const res = await fetch('/calculate_area', { method: 'POST', body: fd });
    const data = await res.json();

    if (!res.ok) {
      throw new Error(data?.error || 'فشل الطلب.');
    }

    // صورة المعاينة
    if (convertedImage && data.image_base64) {
      convertedImage.src = 'data:image/jpeg;base64,' + data.image_base64;
      convertedImage.onload = function () {
        const w = convertedImage.naturalWidth || 0;
        const h = convertedImage.naturalHeight || 0;
        if (imgSize) imgSize.textContent = (w && h) ? `${w}×${h}px` : '—';
      };
    }

    // المساحات
    if (areaCm2) areaCm2.value = (data.area_cm2_physical != null) ? data.area_cm2_physical.toFixed(4) : '';
    if (areaMm2) areaMm2.value = (data.area_mm2_physical != null) ? data.area_mm2_physical.toFixed(2) : '';

    // إحصاءات
    if (blackArea) {
      const pct = (data.blackness_percent != null) ? data.blackness_percent.toFixed(3) + '%' : '—';
      blackArea.textContent = pct;
    }
    if (whitenessUsed) {
      const wlUsed = (data.whiteness_level != null) ? data.whiteness_level : data.threshold_used;
      whitenessUsed.textContent = (wlUsed != null) ? wlUsed : '—';
    }

  } catch (e) {
    alert(e.message || e);
  } finally {
    showLoading(false);
    calculateBtn?.removeAttribute('disabled');
  }
}

// زر "حساب المساحة"
if (calculateBtn) {
  calculateBtn.addEventListener('click', calculateArea);
}
