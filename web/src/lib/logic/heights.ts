// Positions in a list whose rows are measured one by one. Every call is O(log n).
export class Heights {
  total = 0
  private readonly values: number[]
  private readonly tree: number[] // a Fenwick tree of `values`, from 1

  constructor(heights: number[]) {
    this.values = [...heights]
    this.tree = [0, ...heights]
    for (let i = 1; i < this.tree.length; i++) {
      const parent = i + (i & -i)
      if (parent < this.tree.length) this.tree[parent]! += this.tree[i]!
      this.total += heights[i - 1]!
    }
  }

  set(i: number, height: number): void {
    const change = height - this.values[i]!
    if (!change) return
    this.values[i] = height
    this.total += change
    for (let k = i + 1; k < this.tree.length; k += k & -k) this.tree[k]! += change
  }

  // Where row `i` starts.
  offset(i: number): number {
    let sum = 0
    for (let k = i; k > 0; k -= k & -k) sum += this.tree[k]!
    return sum
  }

  // The row at `y`; the first or the last one for a place outside.
  indexAt(y: number): number {
    const count = this.values.length
    let index = 0
    let rest = y
    for (let step = 1 << Math.floor(Math.log2(count || 1)); step > 0; step >>= 1) {
      if (index + step <= count && this.tree[index + step]! <= rest) {
        index += step
        rest -= this.tree[index]!
      }
    }
    return Math.max(0, Math.min(index, count - 1))
  }
}
