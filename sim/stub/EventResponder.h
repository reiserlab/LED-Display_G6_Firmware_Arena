#pragma once
class EventResponder; typedef EventResponder& EventResponderRef;
class EventResponder{ public: void(*fn_)(EventResponderRef)=nullptr; void attachImmediate(void(*f)(EventResponderRef)){fn_=f;} void attach(void(*)(EventResponderRef)){} void setContext(void*p){c=p;} void*getContext(){return c;} void setData(void*p){d=p;} void*getData(){return d;} void clearEvent(){} void triggerEvent(int=0,void* =nullptr){if(fn_)fn_(*this);} int getStatus(){return 0;} void*c=nullptr;void*d=nullptr; };
