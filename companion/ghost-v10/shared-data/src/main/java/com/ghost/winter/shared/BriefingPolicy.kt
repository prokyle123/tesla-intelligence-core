package com.ghost.winter.shared

import java.time.Instant
import java.time.ZoneId
import java.time.temporal.ChronoUnit

/** One attempt in each local clock hour; never replay missed hours. */
fun briefingHour(now:Long,zone:ZoneId):Long = Instant.ofEpochMilli(now).atZone(zone).truncatedTo(ChronoUnit.HOURS).toInstant().toEpochMilli()
fun briefingAllowed(now:Long,zone:ZoneId,lastAttempt:Long,enabled:Boolean,quiet:Boolean,muteUntil:Long,dnd:Boolean,fresh:Boolean,allowStale:Boolean):Boolean {
    if(!enabled || dnd || now<muteUntil || (!fresh && !allowStale)) return false
    val hour=Instant.ofEpochMilli(now).atZone(zone).hour
    if(quiet && (hour>=22 || hour<7)) return false
    return lastAttempt < briefingHour(now,zone)
}
