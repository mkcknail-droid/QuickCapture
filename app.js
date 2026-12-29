(function () {
  const cfg = window.SITE_CONFIG || {};
  const repo = (cfg.githubRepo || "").trim();
  const version = cfg.version || "v1.0.0";
  const asset = cfg.assetFileName || `QuickCapture-${version}-win64.zip`;
  const isConfigured = repo && !repo.includes("YOUR_GITHUB_USERNAME");

  const downloadUrl = isConfigured
    ? `https://github.com/${repo}/releases/download/${version}/${asset}`
    : "#download";
  const repoUrl = isConfigured ? `https://github.com/${repo}` : "#download";

  const badge = document.getElementById("heroVersionBadge");
  if (badge) {
    badge.textContent = `${version} · 免费开源 · 仅专注截屏与录屏`;
  }

  const sizeEl = document.getElementById("fileSizeText");
  if (sizeEl && cfg.fileSize) {
    sizeEl.textContent = cfg.fileSize;
  }

  const footerVer = document.getElementById("footerVersion");
  if (footerVer) {
    footerVer.textContent = `${version} (${cfg.releaseDate || ""})`.trim();
  }

  const dlButtons = [
    document.getElementById("primaryDownloadBtn"),
    document.getElementById("navDownloadBtn"),
    document.getElementById("footerDownloadLink"),
  ];
  const ghBtn = document.getElementById("githubRepoBtn");
  const footerGh = document.getElementById("footerGithubLink");
  const toast = document.getElementById("toast");

  function showToast(msg) {
    if (!toast) return;
    toast.textContent = msg;
    toast.classList.add("show");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => toast.classList.remove("show"), 3600);
  }

  dlButtons.forEach(function (btn) {
    if (!btn) return;
    btn.href = downloadUrl;
    if (isConfigured) {
      btn.setAttribute("download", asset);
    }
    btn.addEventListener("click", function (e) {
      if (!isConfigured) {
        e.preventDefault();
        showToast("尚未配置 GitHub 仓库：请在 config.js 中填入你的 githubRepo");
      } else {
        showToast(`正在开始下载 ${asset}…`);
      }
    });
  });

  [ghBtn, footerGh].forEach(function (el) {
    if (!el) return;
    el.href = repoUrl;
    if (!isConfigured) {
      el.removeAttribute("target");
      el.addEventListener("click", function (e) {
        e.preventDefault();
        showToast("请在 website/config.js 中填入你的 GitHub 仓库地址");
      });
    }
  });
})();
