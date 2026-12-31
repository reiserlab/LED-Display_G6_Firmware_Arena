#pragma once
#include <Arduino.h>
namespace qindesign{namespace network{
struct IPAddress{uint8_t b[4]={0};uint8_t operator[](int i)const{return b[i];} operator uint32_t()const{return 0;}};
struct EthernetClient: Stream{ operator bool()const{return false;} bool connected(){return false;} void stop(){} void close(){} void abort(){} bool setNoDelay(bool){return true;} bool isNoDelay(){return true;} void closeOutput(){} int read()override{return -1;} int read(uint8_t*,size_t){return 0;} using Print::write; size_t writeFully(const uint8_t*,size_t n){return n;} IPAddress remoteIP(){return {};} uint16_t remotePort(){return 0;} bool setOutgoingDiffServ(uint8_t){return true;}};
struct EthernetServer{ EthernetServer(uint16_t=0){} void begin(){} bool begin(uint16_t){return true;} EthernetClient accept(){return {};} EthernetClient available(){return {};} operator bool()const{return true;} };
struct EthernetClass{ bool begin(){return true;} IPAddress localIP(){return {};} void macAddress(uint8_t*m){memset(m,2,6);} void loop(){} bool linkState(){return false;} void setHostname(const char*){} bool waitForLocalIP(uint32_t){return false;} void onLinkState(std::function<void(bool)>){} void onAddressChanged(std::function<void()>){} };
extern EthernetClass Ethernet;
}}
