"""Chronological equal-day empirical prediction interval research."""
from collections import defaultdict
import math
import statistics

DAY = 86400
ALPHA = .10


def weighted_quantile(pairs, threshold):
    total=sum(weight for _,weight in pairs)
    position=0
    for value,weight in sorted(pairs):
        position+=weight
        if position>=threshold*total:
            return value
    return None


def width(history, cutoff, regime, probability=.90):
    # Rows represent prior out-of-sample errors from completed windows.
    grouped=defaultdict(list)
    specific=defaultdict(list)
    for row in history:
        issued,maturity,condition,absolute=row[:4]
        if maturity < cutoff and issued >= cutoff-28*DAY:
            day=int(issued//DAY)
            grouped[day].append(absolute)
            if condition==regime:
                specific[day].append(absolute)
    if len(grouped)<5 or sum(map(len,grouped.values()))<30:
        return None
    pairs=[(value,1/len(values)) for values in grouped.values() for value in values]
    pooled=weighted_quantile(pairs,probability)
    if len(specific)<5 or sum(map(len,specific.values()))<20:
        return pooled
    local=weighted_quantile([(value,1/len(values)) for values in specific.values()
                             for value in values],probability)
    shrink=len(specific)/(len(specific)+8)
    return (1-shrink)*pooled+shrink*local


def interval_loss(error, half_width):
    return 2*half_width+2/ALPHA*max(0,error-half_width)


def asymmetric(history, cutoff, regime):
    days=defaultdict(list)
    local=defaultdict(list)
    for row in history:
        issue,maturity,condition,_=row[:4]
        if len(row)!=5 or maturity>=cutoff or issue<cutoff-28*DAY:
            continue
        day=int(issue//DAY)
        days[day].append(row[4])
        if condition==regime:
            local[day].append(row[4])
    if len(days)<5 or sum(map(len,days.values()))<30:
        return None
    pairs=[(value,1/len(group)) for group in days.values() for value in group]
    edges=[weighted_quantile(pairs,q) for q in (.05,.95)]
    if len(local)>=5 and sum(map(len,local.values()))>=20:
        local_pairs=[(value,1/len(group)) for group in local.values() for value in group]
        shrink=len(local)/(len(local)+8)
        edges=[(1-shrink)*edge+shrink*weighted_quantile(local_pairs,q)
               for edge,q in zip(edges,(.05,.95))]
    return edges


def blocked_radius(history, cutoff):
    days=defaultdict(list)
    for issue,maturity,_,absolute,*_ in history:
        if maturity<cutoff and issue>=cutoff-45*DAY:
            days[int(issue//DAY)].append(absolute)
    maxima=sorted(max(errors) for errors in days.values())
    index=math.ceil((len(maxima)+1)*.90)-1
    return maxima[index] if len(maxima)>=9 and index<len(maxima) else None


def evaluate(outcomes):
    evaluations=defaultdict(list)
    earlier=[]
    by_day=defaultdict(list)
    for row in outcomes:
        by_day[int(row[0]//DAY)].append(row)
    for day, rows in sorted(by_day.items()):
        cutoff=day*DAY
        blocked=blocked_radius(earlier,cutoff)
        past=sorted(row[3] for row in earlier if row[1]<cutoff)
        index=math.ceil((len(past)+1)*.90)-1
        if len(past)>=30 and index<len(past):
            for row in rows:
                _,_,regime,error=row[:4]
                adaptive=width(earlier,cutoff,regime)
                if adaptive is None:
                    continue
                pooled=past[index]
                tail=width(earlier,cutoff,regime,.95)
                guarded=min(1.25*pooled,max(pooled,tail))
                for policy,radius in (('pooled_rows',pooled),('recent_day_weighted',adaptive),
                                      ('guarded_recent_tail',guarded)):
                    evaluations[policy].append((day,error<=radius,2*radius,interval_loss(error,radius)))
                if blocked is not None:
                    evaluations['chronological_block_max'].append(
                        (day,error<=blocked,2*blocked,interval_loss(error,blocked)))
                interval=asymmetric(earlier,cutoff,regime)
                if interval and len(row)==5:
                    lower,upper=interval
                    signed=row[4]
                    span=upper-lower
                    loss=span+2/ALPHA*max(0,lower-signed,signed-upper)
                    evaluations['asymmetric_days'].append((day,lower<=signed<=upper,span,loss))
        earlier.extend(rows)
    results={}
    for label, rows in evaluations.items():
        days=defaultdict(list)
        for day,hit,span,loss in rows:
            days[day].append((hit,span,loss))
        results[label]={
            'days':len(days),'windows':len(rows),'hits':sum(r[1] for r in rows),
            'all_covered_days':sum(all(row[0] for row in group) for group in days.values()),
            'mean_width':statistics.mean(statistics.mean(r[1] for r in group) for group in days.values()),
            'interval_score':statistics.mean(statistics.mean(r[2] for r in group) for group in days.values()),
        }
    return results
