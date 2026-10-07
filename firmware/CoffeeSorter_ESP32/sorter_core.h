#pragma once
#include <stdint.h>
#include <stddef.h>
// Tăng hai giới hạn này nếu thời gian di chuyển camera→khối1 / khối1→khối2 dài hơn.
static constexpr uint32_t FIRST_MAX_AGE_MS=8000, SECOND_MAX_AGE_MS=15000;
template<class T, size_t N> struct Ring {
  T data[N]{};size_t head=0,count=0;
  bool push(const T& v){if(count==N)return false;data[(head+count)%N]=v;++count;return true;}
  T& front(){return data[head];}
  T pop(){T v=data[head];head=(head+1)%N;--count;return v;}
  void clear(){head=count=0;}
};
struct Fruit {uint32_t seq,created;char route;};
struct Shot {uint32_t seq,created;};
struct Timing {uint32_t wait=100,pulse=80,rest=300;};
struct Actuator {uint8_t phase=0;uint32_t started=0;Ring<Shot,8> shots;};
struct SorterCore {
  bool armed=false;uint32_t lastSeq=0;uint8_t lastLane=0;char lastRoute=0;
  Ring<Fruit,32> first[4],second[4];Actuator channels[8];Timing timing[8];
  void (*output)(uint8_t,bool)=nullptr;
  void (*event)(uint32_t,uint8_t,const char*)=nullptr;
  void (*fault)(const char*)=nullptr;
  static bool elapsed(uint32_t n,uint32_t s,uint32_t d){return uint32_t(n-s)>=d;}
  void clear(){
    for(uint8_t i=0;i<8;++i){if(output)output(i,false);channels[i].phase=0;channels[i].shots.clear();}
    for(uint8_t i=0;i<4;++i){first[i].clear();second[i].clear();}
  }
  void stop(){armed=false;clear();}
  void trip(const char* why){stop();if(fault)fault(why);}
  void arm(){clear();lastSeq=0;lastLane=0;lastRoute=0;armed=true;}
  // ACK lặp lại không tạo thêm hạt. Cùng seq nhưng khác nội dung bị từ chối.
  bool accept(uint32_t seq,uint8_t lane,char route,uint32_t now){
    if(!armed||!seq||lane<1||lane>4||(route!='U'&&route!='D'&&route!='R'&&route!='X'))return false;
    if(seq==lastSeq)return lane==lastLane&&route==lastRoute;
    if(seq<lastSeq)return false;
    if(!first[lane-1].push({seq,now,route})){trip("QUEUE1_FULL");return false;}
    lastSeq=seq;lastLane=lane;lastRoute=route;return true;
  }
  void sensor(uint8_t index,uint32_t now){
    if(!armed||index>=8)return;
    uint8_t lane=index%4;bool stage2=index>=4;
    auto& q=stage2?second[lane]:first[lane];
    if(!q.count){trip(stage2?"UNMATCHED_SENSOR2":"UNMATCHED_SENSOR1");return;}
    Fruit item=q.pop();
    if(elapsed(now,item.created,stage2?SECOND_MAX_AGE_MS:FIRST_MAX_AGE_MS)){trip("STALE_ITEM");return;}
    bool eject=stage2?(item.route=='D'||item.route=='X'):(item.route=='U');
    if(eject){
      if(!channels[index].shots.push({item.seq,now})){trip("SHOT_QUEUE_FULL");return;}
      if(event)event(item.seq,stage2?2:1,"WAIT");
    }else{
      if(!stage2&&!second[lane].push({item.seq,now,item.route})){trip("QUEUE2_FULL");return;}
      if(event)event(item.seq,stage2?2:1,"PASS");
    }
  }
  void tick(uint32_t now){
    if(!armed)return;
    for(uint8_t i=0;i<4;++i){
      if((first[i].count&&elapsed(now,first[i].front().created,FIRST_MAX_AGE_MS))||
         (second[i].count&&elapsed(now,second[i].front().created,SECOND_MAX_AGE_MS))){trip("STALE_QUEUE");return;}
    }
    // Tắt mọi xung hết hạn trước khi xử lý các xung mới.
    for(uint8_t i=0;i<8;++i){auto& c=channels[i];auto& t=timing[i];
      if(c.phase==1&&elapsed(now,c.started,t.pulse)){if(output)output(i,false);c.phase=2;c.started=now;}
      if(c.phase==2&&elapsed(now,c.started,t.rest))c.phase=0;
    }
    for(uint8_t i=0;i<8;++i){auto& c=channels[i];auto& t=timing[i];
      if(c.shots.count&&elapsed(now,c.shots.front().created,t.wait)){
        if(c.phase!=0){trip("PULSE_OVERLAP");return;}
        auto s=c.shots.pop();c.phase=1;c.started=now;
        if(output)output(i,true);
        if(event)event(s.seq,i>=4?2:1,"ACT");
      }
    }
  }
};
