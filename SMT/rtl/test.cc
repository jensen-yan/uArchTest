#include "VAdmission.h"
#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <random>

VAdmission dut;
long long checks;

// Reference: independently ask both threads, insert winner, recompute second limit.
void check(int u, int v, int n, int m, int a, int b, int x, int y,
           int r, int s, int turn, int pref, int tie, int mode,
           int observed = -1, int loss = -1) {
    dut.u0=u; dut.u1=v; dut.n0=n; dut.n1=m; dut.a0=a; dut.a1=b;
    dut.en0=x; dut.en1=y; dut.r0=r; dut.r1=s; dut.turn=turn;
    dut.prefer1=pref; dut.equal_score=tie; dut.mode=mode;
    dut.eval();
    int used[]={u,v}, need[]={n,m}, actual[]={a,b}, reserve[]={r,s}, en[]={x,y};
    auto fits = [&](int t) {
        int limit = 352 - std::max(reserve[1-t], used[1-t]);
        return en[t] && need[t] && used[t] + need[t] <= limit;
    };
    bool ready[]={fits(0),fits(1)};
    if (mode==1) tie=1;
    if (mode==2 || mode==3) {
        int unit = mode==2 ? 1 : 16;
        tie=u/unit==v/unit;
        pref=v/unit<u/unit;
    }
    bool rotate=mode && tie;
    int first=rotate ? turn : pref, grant=0, retry=0, next=turn;
    for (int t : {first,1-first}) {
        if (!ready[t]) continue;
        if (fits(t)) {
            used[t]+=actual[t];
            grant|=1<<t;
        } else {
            retry=1;
            if (rotate) next=t;
        }
    }
    ++checks;
    if (dut.grant!=grant || dut.retry!=retry || dut.next_turn!=next ||
        (observed>=0 && (observed!=grant || loss!=retry))) {
        fprintf(stderr,"Mismatch %lld mode %d used %d/%d need %d/%d rtl %d/%d ref %d/%d trace %d/%d\n",
                checks,mode,u,v,n,m,dut.grant,dut.retry,grant,retry,observed,loss);
        exit(1);
    }
}

int main() {
    std::array<unsigned char,18> p;
    int prev=-1;
    while (size_t k=fread(p.data(),1,p.size(),stdin)) {
        if (k!=18 || (checks%73729 && prev!=p[12])) return 2;
        check(p[0]+256*p[1],p[2]+256*p[3],p[4],p[5],p[6],p[7],p[8],p[9],
              p[10],p[11],p[12],p[13],p[14],p[15],p[16],p[17]);
        prev=dut.next_turn;
    }
    printf("trace %lld\n",checks);
    if (checks!=60*73729) return 3;
    checks=0;
    for (int r : {64,72,176})
    for (int s : {64,72,176}) {
        if ((r==176)!=(s==176)) continue;
        for (int u=0; u<=352; u++)
        for (int v=0; v<=352-u; v++)
        for (int n=0; n<=5; n++)
        for (int m=0; m<=5; m++)
        for (int pref : {0,1})
            check(u,v,n,m,n,m,1,1,r,s,0,pref,0,0);
    }
    printf("full windows %lld\n",checks);
    checks=0;
    std::mt19937 gen(20261215);
    for (int i=0; i<1000000; i++) {
        int total=352-gen()%11, u=gen()%(total+1), n=gen()%6, m=gen()%6;
        int a=gen()%(n+1), b=gen()%(m+1), flags=gen()%32;
        check(u,total-u,n,m,a,b,flags&1,(flags>>1)&1,72,64,
              (flags>>2)&1,(flags>>3)&1,flags>>4,i%5);
    }
    printf("random squash and gates %lld\n",checks);
}
