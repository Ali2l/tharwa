import { finiteNumber } from './format.js'

// A common initial date prevents misleading comparisons between series.
export function indexSeries(points, keys) {
  const start = points.findIndex(point => keys.every(key => {
    const value = finiteNumber(point[key])
    return value !== null && value > 0
  }))
  return points.map((point, index) => ({
    ...point,
    ...Object.fromEntries(keys.map(key => {
      const value = finiteNumber(point[key])
      return [key, start < 0 || index < start || value === null ? null : value / Number(points[start][key]) * 100]
    })),
  }))
}

export function prepareChartPoints(points, series, stacked = false) {
  const stack = series.filter(item => !item.dashed)
  const lastKnown = new Map()
  return (points || []).map(point => {
    const clean = { ...point }
    series.forEach(item => { clean[item.key] = finiteNumber(point[item.key]) })
    if (stacked) {
      clean.chartCarry = {}
      stack.forEach(item => {
        const value = clean[item.key]
        if (value !== null) {
          lastKnown.set(item.key, { value, date: point.date })
        } else if (lastKnown.has(item.key)) {
          const previous = lastKnown.get(item.key)
          clean[item.key] = previous.value
          clean.chartCarry[item.key] = { ...previous }
        }
      })
      // Before every sleeve has a known value, a stack would imply invented zeroes.
      if (stack.some(item => clean[item.key] === null)) {
        stack.forEach(item => { clean[item.key] = null })
        clean.chartCarry = {}
      }
    }
    return clean
  })
}

export function chartDomain(points, series, stacked = false) {
  const values = []
  for (const point of points) {
    if (stacked) {
      const components = series.filter(item => !item.dashed).map(item => finiteNumber(point[item.key]))
      if (components.length && components.every(value => value !== null)) values.push(components.reduce((sum, value) => sum + value, 0))
      series.filter(item => item.dashed).forEach(item => {
        const value = finiteNumber(point[item.key])
        if (value !== null) values.push(value)
      })
    } else {
      series.forEach(item => {
        const value = finiteNumber(point[item.key])
        if (value !== null) values.push(value)
      })
    }
  }
  if (!values.length) return [0, 1]
  const minimum = Math.min(...values), maximum = Math.max(...values)
  const padding = (maximum - minimum || Math.abs(maximum) * 0.1 || 1) * 0.08
  return stacked ? [Math.min(0, minimum), maximum + padding] : [minimum - padding, maximum + padding]
}

export function hasChartHistory(points, series) {
  return series.some(item => points.filter(point => finiteNumber(point[item.key]) !== null).length >= 2)
}

export function lastValidIndex(points, key) {
  for (let index = points.length - 1; index >= 0; index -= 1) {
    if (finiteNumber(points[index][key]) !== null) return index
  }
  return -1
}
