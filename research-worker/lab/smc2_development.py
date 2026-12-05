"""Small CPU SMC² prototype for one unknown effective charging coefficient.

Uniform bounded parameter prior, adaptive inner/outer resampling and a
pseudo-marginal random-walk move on the outer resampling schedule.
"""
import math

import numpy as np

import particle


def estimate(rows, *, outer=48, inner=128, seed=707, retention=.0659,
             process=.7, sigma=1.25, coefficient_max=4., proposal=.25):
    if len(rows)<2 or min(outer,inner)<2:
        raise ValueError('Requires at least two observations and particles at each level')
    rng=np.random.default_rng(seed)
    transitions=[]
    for a,b in zip(rows,rows[1:]):
        dt=(b[0]-a[0])/3600
        if not 0<dt<=1/12+1e-9:
            raise ValueError('Unsupported measurement gap')
        decay=math.exp(-retention*dt)
        response=-math.expm1(-retention*dt)
        transitions.append((decay,response*a[2],response*a[3]/retention,process*math.sqrt(dt),b[1]))

    def initialize(count):
        return (rows[0][1]+rng.normal(0,sigma,size=(count,inner)),
                np.full((count,inner),-math.log(inner)))

    def advance(theta, state, log_weights, entry):
        decay,ambient,heat,noise,observed=entry
        states=state*decay+ambient+theta[:,None]*heat+rng.normal(0,noise,size=state.shape)
        weights=log_weights-.5*((observed-states)/sigma)**2-math.log(sigma*math.sqrt(2*math.pi))
        peak=weights.max(axis=1)
        log_increment=peak+np.log(np.exp(weights-peak[:,None]).sum(axis=1))
        weights-=log_increment[:,None]
        normalized=np.exp(weights)
        ess=1/(normalized**2).sum(axis=1)
        for i in np.flatnonzero(ess<inner/2):
            indices=particle.systematic(normalized[i],inner,rng.random())
            states[i]=states[i,indices]
            weights[i].fill(-math.log(inner))
        return states,weights,log_increment,ess

    theta=rng.uniform(0,coefficient_max,size=outer)
    states,log_weights=initialize(outer)
    log_outer=np.full(outer,-math.log(outer))
    log_like=np.zeros(outer)
    diagnostics=[]
    for t,entry in enumerate(transitions):
        states,log_weights,inc,inner_ess=advance(theta,states,log_weights,entry)
        log_like+=inc
        log_outer+=inc
        mass,log_total=particle.normalize(log_outer)
        log_outer-=log_total
        ess=1/float(mass@mass)
        accepted=0
        resampled=ess<outer/2
        if resampled:
            indices=particle.systematic(mass,outer,rng.random())
            theta=theta[indices]; states=states[indices];log_weights=log_weights[indices];log_like=log_like[indices]
            log_outer.fill(-math.log(outer))
            candidate=theta+rng.normal(0,proposal,outer)
            for i in np.flatnonzero((candidate>=0)&(candidate<=coefficient_max)):
                proposed,weights=initialize(1)
                likelihood=0.
                for past in transitions[:t+1]:
                    proposed,weights,l,ignored=advance(candidate[i:i+1],proposed,weights,past)
                    likelihood+=l[0]
                # Outside-prior proposals were rejected. The remaining proposal is symmetric.
                if math.log(rng.random())<likelihood-log_like[i]:
                    theta[i]=candidate[i];states[i]=proposed[0];log_weights[i]=weights[0];log_like[i]=likelihood
                    accepted+=1
        diagnostics.append({'observation_at':rows[t+1][0],'outer_ess':ess,'inner_ess_mean':float(inner_ess.mean()),
                            'outer_resampled':resampled,'accepted_rejuvenations':accepted,
                            'weighted_heat':float(theta@np.exp(log_outer))})
    return {'parameter':particle.summary(theta,np.exp(log_outer)),'diagnostics':diagnostics,
            'latent':particle.summary(states.ravel(),(np.exp(log_outer)[:,None]*np.exp(log_weights)).ravel())}
