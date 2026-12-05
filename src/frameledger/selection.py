"""Exact policies on observed presentation times, not estimated frame rates."""
import re
from bisect import bisect_right
from fractions import Fraction

from .errors import InputError


def parse_time(value,*,derived=False):
    if not isinstance(value,str) or len(value)>(160 if derived else 96) or not re.fullmatch(r'-?(?:\d+(?:\.\d+)?|\d+/\d+)',value):
        raise InputError('time must be a bounded exact decimal or rational string')
    try:
        result=Fraction(value)
    except (ValueError,ZeroDivisionError) as exc:
        raise InputError('invalid rational time') from exc
    # Derived errors/origin sums can multiply request and native timebase denominators.
    if abs(result.numerator)>(10**48 if derived else 10**24) or result.denominator>(10**36 if derived else 10**18):
        raise InputError('time exceeds rational magnitude budget')
    return result


MAX_SELECTION_REQUESTS=128


class StreamingSelector:
    """Select at most 128 exact times while retaining one candidate per request.

    Observed rows are never retained. Nearest ties keep the earlier candidate,
    matching :func:`select_indices`; previous selection advances only through
    timestamps not after the request.
    """

    def __init__(self,requests,*,origin='first-frame',policy='nearest'):
        if policy not in ('nearest','previous'):
            raise InputError('policy must be nearest or previous')
        if origin not in ('first-frame','media'):
            raise InputError('origin must be first-frame or media')
        if not isinstance(requests,list) or not 0<len(requests)<=MAX_SELECTION_REQUESTS:
            raise InputError('requests must contain 1..128 exact time strings')
        self.origin=origin
        self.policy=policy
        self._requests=[parse_time(value) for value in requests]
        self._wanted: list[Fraction]=[]
        self._indices: list[int | None]=[None]*len(requests)
        self._candidate_times: list[Fraction | None]=[None]*len(requests)
        self._first: Fraction | None=None
        self._last: Fraction | None=None

    def __call__(self,_index,row):
        self.observe(row)

    def observe(self,row):
        stamp=Fraction(row['media_time'])
        last=self._last
        if self._first is None:
            self._first=stamp
            offset=stamp if self.origin=='first-frame' else Fraction(0)
            self._wanted=[request+offset for request in self._requests]
        elif last is not None and stamp<=last:
            raise InputError('observed PTS must be strictly increasing')
        self._last=stamp
        for position,wanted in enumerate(self._wanted):
            current=self._candidate_times[position]
            if self.policy=='previous':
                chosen=stamp<=wanted
            else:
                chosen=current is None or abs(stamp-wanted)<abs(current-wanted)
            if chosen:
                self._indices[position]=row['index']
                self._candidate_times[position]=stamp

    def outside_positions(self):
        first,last=self._first,self._last
        if first is None or last is None:
            raise InputError('no decoded frames; no evidence')
        return [position for position,wanted in enumerate(self._wanted)
                if not first<=wanted<=last]

    def finish(self):
        if self.outside_positions():
            raise InputError('request is outside the first-to-last observed PTS domain')
        return list(self._wanted),list(self._indices)


def select_indices(timestamps,requests,policy):
    if policy not in ('nearest','previous'):
        raise InputError('policy must be nearest or previous')
    if not isinstance(timestamps,list) or not timestamps or not isinstance(requests,list) or not requests:
        raise InputError('timestamps and requests must be nonempty lists')
    if any(not isinstance(t,Fraction) for t in timestamps+requests):
        raise InputError('selection requires exact Fraction values')
    if any(a>=b for a,b in zip(timestamps,timestamps[1:],strict=False)):
        raise InputError('observed PTS must be strictly increasing')
    result=[]
    for t in requests:
        if not timestamps[0]<=t<=timestamps[-1]:
            raise InputError('request is outside the first-to-last observed PTS domain')
        left=bisect_right(timestamps,t)-1
        if policy=='nearest' and left+1<len(timestamps) and timestamps[left+1]-t<t-timestamps[left]:
            left+=1
        result.append(left)
    return result
