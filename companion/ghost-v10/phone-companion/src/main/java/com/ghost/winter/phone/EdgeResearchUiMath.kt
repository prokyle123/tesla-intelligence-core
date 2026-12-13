package com.ghost.winter.phone

internal object EdgeResearchUiMath {
    fun bucket(at: Long, start: Long, end: Long, count: Int): Int? {
        require(end > start && count in 1..120)
        if (at < start || at > end) return null
        return ((at-start).toDouble()/(end-start)*count).toInt().coerceIn(0,count-1)
    }
    fun percent(done: Int, total: Int): Int? = if(total>0 && done in 0..total) (100.0*done/total).toInt() else null
    fun rate(count: Long, nanos: Long): Double? = if(count>=0 && nanos>0) count*1e9/nanos else null
    fun cpuFraction(oneCorePercent: Double?, processors: Int): Float? = oneCorePercent?.takeIf { it.isFinite() && it>=0 && processors>0 }?.let { (it/(100.0*processors)).coerceIn(0.0,1.0).toFloat() }
    fun backend(name:String):Int = when {
        name.equals("ARM CPU",true) -> 0
        name.equals("OpenGL ES GPU",true) || name.contains("Adreno",true) -> 1
        name.equals("Qualcomm HTP",true) -> 2
        else -> 3
    }
}