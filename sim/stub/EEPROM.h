#pragma once
#include <Arduino.h>
struct EEPROMClass{ uint8_t m[4284]; EEPROMClass(){memset(m,0xFF,sizeof m);} uint8_t read(int a){return m[a];} void write(int a,uint8_t v){m[a]=v;} void update(int a,uint8_t v){m[a]=v;} int length(){return sizeof m;} template<class T>T&get(int a,T&t){memcpy((void*)&t,m+a,sizeof t);return t;} template<class T>const T&put(int a,const T&t){memcpy(m+a,(const void*)&t,sizeof t);return t;} };
extern EEPROMClass EEPROM;
