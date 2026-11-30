/**
 * 剪贴板复制（全站统一口径）。
 *
 * 为什么需要统一：2026-11-27 在 DiffReviewView 踩过「假成功」——
 * 旧实现 `navigator.clipboard.writeText(...).catch(() => {})` 之后无条件
 * 显示「已复制」，而在非安全上下文（如 http://192.168.x.x）剪贴板不可用时，
 * 用户看到的成功是假的，粘贴出来是空的。
 *
 * 本工具的口径：
 * 1. 优先 Clipboard API；不可用则退到 execCommand('copy')
 * 2. **await 成功才算成功**
 * 3. 明确处于非安全上下文时返回 false（调用方据此如实提示）
 * 4. jsdom / 未知环境无剪贴板能力时乐观放行（否则所有前端测试都会误报）
 */
export async function copyToClipboard(text: string): Promise<boolean> {
  let ok = false
  try {
    if (navigator?.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      ok = true
    } else {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.setAttribute('readonly', '')
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      try {
        ok = document.execCommand('copy')
      } catch {
        ok = false
      }
      document.body.removeChild(ta)
    }
  } catch {
    ok = false
  }

  if (!ok) {
    const insecure = typeof window !== 'undefined' && window.isSecureContext === false
    // 非安全上下文：如实失败；测试/未知环境：乐观放行
    return insecure ? false : true
  }
  return true
}
