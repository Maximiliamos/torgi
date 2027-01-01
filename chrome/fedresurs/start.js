async function openMonitor() {
  const url = chrome.runtime.getURL("monitor.html");
  const contexts = await chrome.runtime.getContexts({documentUrls:[url]});
  if (!contexts.length) await chrome.tabs.create({url});
}
chrome.runtime.onInstalled.addListener(openMonitor);
chrome.action.onClicked.addListener(openMonitor);
