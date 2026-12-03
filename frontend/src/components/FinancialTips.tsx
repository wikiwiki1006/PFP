import { useState, useEffect } from 'react'
import { FINANCIAL_TIPS as TIPS } from '@/lib/financialTips'


export function FinancialTips() {
  const [idx, setIdx]         = useState(() => Math.floor(Math.random() * TIPS.length))
  const [visible, setVisible] = useState(true)

  useEffect(() => {
    const id = setInterval(() => {
      setVisible(false)
      setTimeout(() => {
        setIdx(i => (i + 1) % TIPS.length)
        setVisible(true)
      }, 350)
    }, 4000)
    return () => clearInterval(id)
  }, [])

  const tip = TIPS[idx]

  return (
    <div
      className="px-3 py-2 rounded border border-[#1e2d40] bg-[#06091200]"
      style={{ transition: 'opacity 0.35s ease', opacity: visible ? 1 : 0 }}
    >
      <span className="text-[10px] font-bold text-[#10b981] mr-2">{tip.term}</span>
      <span className="text-[10px] text-[#64748b]">{tip.desc}</span>
    </div>
  )
}
