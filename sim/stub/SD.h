#pragma once
#include <Arduino.h>
#include <memory>
#include <string>
#include <vector>
#include <map>
#define O_RDONLY 0
#define O_RDWR 2
#define O_WRITE 1
#define O_CREAT 0x200
#define O_TRUNC 0x400
#define FILE_READ 0
#define FILE_WRITE 1
#define FILE_WRITE_BEGIN 2
#define BUILTIN_SDCARD 254
#define FIFO_SDIO 0
#define DMA_SDIO 1
struct SdioConfig{ SdioConfig(int=0){} };
struct DateTimeFields{uint8_t sec,min,hour,wday,mday,mon,year;};
typedef std::vector<uint8_t> Blob;
struct File: Stream { std::shared_ptr<Blob> b; std::string n; size_t p=0; bool open_=false, dir_=false; std::vector<std::string> kids; size_t k=0;
 operator bool()const{return open_;} int available()override{return b?(int)(b->size()-p):0;} int read()override{return b&&p<b->size()?(*b)[p++]:-1;}
 size_t read(void*d,size_t c){ if(!b)return 0; size_t r=std::min(c,b->size()-std::min(p,b->size())); memcpy(d,b->data()+p,r); p+=r; return r;}
 size_t write(const uint8_t*d,size_t c)override{ if(!b)return 0; if(b->size()<p+c)b->resize(p+c); memcpy(b->data()+p,d,c); p+=c; return c;} size_t write(uint8_t v)override{return write(&v,1);} size_t write(const void*d,size_t c){return write((const uint8_t*)d,c);}
 bool seek(uint64_t q,int=0){p=q;return b&&q<=b->size();} uint64_t position(){return p;} uint64_t size(){return b?b->size():0;} bool truncate(uint64_t z=0){if(b)b->resize(z);return true;} bool close(){const bool was=open_;open_=false;b.reset();return was;} bool sync(){return open_;} void flush(){} bool seekSet(uint64_t q){return seek(q);} bool seekCur(int64_t q){return seek(p+q);} uint64_t curPosition(){return p;} uint64_t fileSize(){return size();} uint32_t firstSector(){return size()?(uint32_t)((uintptr_t)b.get()>>4):0;} /* the same for two names of one file */ bool contiguousRange(uint32_t*a,uint32_t*b){*a=0;*b=0;return true;} bool isDirectory(){return dir_;} const char*name(){return n.c_str();} File openNextFile(int=0); void rewindDirectory(){k=0;} bool getModifyTime(DateTimeFields&){return false;} };
struct cid_t{uint8_t mid;char oid[2];char pnm[5];uint8_t r[8];uint16_t mdt(){return 0;} uint8_t prvN(){return 1;} uint8_t prvM(){return 0;} uint32_t psn(){return 1;} int mdtYear(){return 2026;} int mdtMonth(){return 1;} };
struct csd_t{uint8_t c[16];uint32_t capacity(){return 1<<25;}};
inline uint32_t sdCardCapacity(csd_t*){return 1u<<25;}
struct SdCard{ uint8_t errorCode(){return 0;} uint32_t errorData(){return 0;} uint32_t errorLine(){return 0;} bool readCID(cid_t*c){memset(c,0,sizeof*c);memcpy(c->oid,"SI",2);memcpy(c->pnm,"MCARD",5);return true;} bool readCSD(csd_t*c){memset(c,0,sizeof*c);return true;} uint8_t type(){return 3;} uint32_t kHzSdClk(){return 50000;} uint32_t sectorCount(){return 1<<25;} uint32_t status(){return 0;} bool isBusy(){return false;} bool syncDevice(){return true;} };
struct FsVolume{ uint8_t fatType(){return 32;} uint32_t sectorsPerCluster(){return 64;} uint32_t bytesPerCluster(){return 32768;} };
typedef File FsFile;
struct SdFs{ SdCard c_; FsVolume v_; SdCard*card(){return &c_;} FsVolume*vol(){return &v_;} File open(const char*,int=0); template<class...A>bool begin(A...){return true;} uint32_t clusterCount(){return 1000;} uint32_t bytesPerCluster(){return 32768;} int64_t freeClusterCount(){return 900;} uint8_t fatType(){return 32;} uint8_t sdErrorCode(){return 0;} uint32_t sdErrorData(){return 0;} };
struct SDClass{ bool none=false; /* no card in the slot */ std::map<std::string,std::shared_ptr<Blob>> f; std::map<std::string,bool> d; SdFs sdfs; bool begin(uint8_t){return !none;} bool mediaPresent(){return !none;} File open(const char*,int=0); bool exists(const char*); bool mkdir(const char*); bool remove(const char*); bool rename(const char*,const char*); bool rmdir(const char*); bool format(int=0,char=0,Print&p=*(Print*)nullptr){f.clear();return !none;} uint64_t totalSize(){return 1ull<<34;} uint64_t usedSize(){return 0;} };
extern SDClass SD;
